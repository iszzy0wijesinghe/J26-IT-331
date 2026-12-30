"""Tests for the GeoNex autonomous learning cycle."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.autonomous_learning_pipeline import (
    create_run_directory,
    discover_environmental_reports,
    load_autonomous_learning_config,
    parse_timestamp,
    run_autonomous_learning_cycle,
    run_environmental_learning,
    run_landslide_learning,
    validate_profile,
    write_json,
)
from components.c3_forecasting.model_lifecycle_manager import (
    load_json,
    verify_checksum,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


@pytest.fixture
def config():
    return load_autonomous_learning_config()


@pytest.fixture
def profile(tmp_path):

    return {
        "environment": "DEVELOPMENT",
        "source_origin": "PHYSICAL_DEMO",
        "configuration_paths": {
            "golden_schema": ("components/c3_forecasting/golden_schema.json"),
            "sensor_registry": ("components/c3_forecasting/sensor_registry.json"),
        },
        "storage_paths": {
            "live_snapshots": str(tmp_path / "live_snapshots"),
        },
    }


@pytest.fixture
def cutoff():

    return datetime(
        2026,
        12,
        30,
        12,
        0,
        tzinfo=UTC,
    )


def seal(
    document,
    checksum_field,
):

    document.pop(
        checksum_field,
        None,
    )

    document[checksum_field] = canonical_sha256(document)

    return document


def create_forecast_cycle(
    root,
    cutoff,
    *,
    target_offset=-30,
    prediction_count=1,
    source_origin="PHYSICAL_DEMO",
    directory_suffix="001",
):

    directory = root / ("c3_cycle_physical_demo_" + directory_suffix)

    directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    origin = cutoff - timedelta(hours=2)

    snapshot = seal(
        {
            "source_origin": source_origin,
            "forecast_origin": origin.isoformat(),
        },
        "snapshot_sha256",
    )

    write_json(
        directory / "cross_sensor_snapshot.json",
        snapshot,
    )

    native = seal(
        {
            "inference_version": ("operational-ml-inference-1.0.0"),
            "source_origin": source_origin,
            "forecast_origin": origin.isoformat(),
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "predictions": [
                {
                    "prediction_id": (f"prediction-{index}"),
                    "target_at": (cutoff + timedelta(minutes=target_offset)).isoformat(),
                }
                for index in range(prediction_count)
            ],
        },
        "inference_report_sha256",
    )

    lifecycle = seal(
        {
            "lifecycle_inference_version": ("lifecycle-inference-1.0.0"),
            "source_origin": source_origin,
            "forecast_origin": origin.isoformat(),
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "native_reports": [
                {
                    "candidate_id": "candidate-001",
                    "role": "ACTIVE",
                    "kind": "environmental",
                    "report": native,
                }
            ],
        },
        "lifecycle_inference_sha256",
    )

    path = directory / ("lifecycle_inference.json")

    write_json(
        path,
        lifecycle,
    )

    return directory, path, lifecycle


def discover(root, cutoff):

    return discover_environmental_reports(
        autonomous_run_root=root,
        source_origin="PHYSICAL_DEMO",
        as_of=cutoff,
    )


def test_default_configuration(config):

    assert config.policy_version == "1.0.0"

    assert config.enable_environmental_learning

    assert config.enable_landslide_learning

    assert config.landslide_outcome_report is None


@pytest.mark.parametrize(
    "value",
    [0, -1, True, 1.5],
)
def test_invalid_timeout(config, value):

    data = config.model_dump()

    data["stage_timeout_seconds"] = value

    with pytest.raises(ValidationError):
        type(config).model_validate(data)


def test_invalid_monitoring_window(config):

    data = config.model_dump()

    data["environmental_performance"]["minimum_samples"] = 1000

    with pytest.raises(ValidationError):
        type(config).model_validate(data)


def test_valid_profile(profile):

    validate_profile(profile)


def test_production_profile_rejected(profile):

    profile["environment"] = "PRODUCTION"

    with pytest.raises(ValueError):
        validate_profile(profile)


def test_external_source_rejected(profile):

    profile["source_origin"] = "EXTERNAL"

    with pytest.raises(ValueError):
        validate_profile(profile)


def test_naive_timestamp_rejected():

    with pytest.raises(ValueError):
        parse_timestamp("2026-12-30T12:00:00")


def test_unique_run_directories(tmp_path):

    first = create_run_directory(
        tmp_path,
        "PHYSICAL_DEMO",
    )

    second = create_run_directory(
        tmp_path,
        "PHYSICAL_DEMO",
    )

    assert first != second

    assert first.is_dir()

    assert second.is_dir()


def test_missing_autonomous_directory(
    tmp_path,
    cutoff,
):

    assert (
        discover(
            tmp_path / "missing",
            cutoff,
        )
        == []
    )


def test_matured_forecast_discovered(
    tmp_path,
    cutoff,
):

    create_forecast_cycle(
        tmp_path,
        cutoff,
    )

    reports = discover(
        tmp_path,
        cutoff,
    )

    assert len(reports) == 1

    assert len(reports[0]["native_report"]["predictions"]) == 1


def test_future_target_excluded(
    tmp_path,
    cutoff,
):

    create_forecast_cycle(
        tmp_path,
        cutoff,
        target_offset=30,
    )

    assert (
        discover(
            tmp_path,
            cutoff,
        )
        == []
    )


def test_empty_predictions_excluded(
    tmp_path,
    cutoff,
):

    create_forecast_cycle(
        tmp_path,
        cutoff,
        prediction_count=0,
    )

    assert (
        discover(
            tmp_path,
            cutoff,
        )
        == []
    )


def test_duplicate_native_report(
    tmp_path,
    cutoff,
):

    create_forecast_cycle(
        tmp_path,
        cutoff,
        directory_suffix="001",
    )

    create_forecast_cycle(
        tmp_path,
        cutoff,
        directory_suffix="002",
    )

    assert (
        len(
            discover(
                tmp_path,
                cutoff,
            )
        )
        == 1
    )


def test_lifecycle_tampering_rejected(
    tmp_path,
    cutoff,
):

    _, path, lifecycle = create_forecast_cycle(
        tmp_path,
        cutoff,
    )

    lifecycle["forecast_origin"] = cutoff.isoformat()

    path.unlink()

    write_json(
        path,
        lifecycle,
    )

    with pytest.raises(ValueError):
        discover(
            tmp_path,
            cutoff,
        )


def test_native_report_tampering_rejected(
    tmp_path,
    cutoff,
):

    _, path, lifecycle = create_forecast_cycle(
        tmp_path,
        cutoff,
    )

    lifecycle["native_reports"][0]["report"]["predictions"][0]["prediction_id"] = "modified"

    seal(
        lifecycle,
        "lifecycle_inference_sha256",
    )

    path.unlink()

    write_json(
        path,
        lifecycle,
    )

    with pytest.raises(ValueError):
        discover(
            tmp_path,
            cutoff,
        )


def test_missing_original_snapshot(
    tmp_path,
    cutoff,
):

    directory, _, _ = create_forecast_cycle(
        tmp_path,
        cutoff,
    )

    (directory / "cross_sensor_snapshot.json").unlink()

    with pytest.raises(ValueError):
        discover(
            tmp_path,
            cutoff,
        )


def test_source_mismatch(
    tmp_path,
    cutoff,
):

    create_forecast_cycle(
        tmp_path,
        cutoff,
        source_origin="SIMULATED",
    )

    with pytest.raises(ValueError):
        discover(
            tmp_path,
            cutoff,
        )


def test_no_environmental_learning_evidence(
    tmp_path,
    profile,
    config,
    cutoff,
):

    result = run_environmental_learning(
        profile=profile,
        config=config,
        run_directory=tmp_path,
        as_of=cutoff,
    )

    assert result["status"] == ("NO_MATURED_ENVIRONMENTAL_REPORTS")

    assert result["eligible_learning_sample_count"] == 0


def test_forecast_without_ledger_not_learned(
    tmp_path,
    profile,
    config,
    cutoff,
):

    from pathlib import Path

    root = Path(profile["storage_paths"]["live_snapshots"]) / "autonomous_runs"

    create_forecast_cycle(
        root,
        cutoff,
    )

    result = run_environmental_learning(
        profile=profile,
        config=config,
        run_directory=tmp_path,
        as_of=cutoff,
    )

    assert result["status"] == ("AWAITING_PROSPECTIVE_FORECAST_LEDGER")

    assert result["eligible_learning_sample_count"] == 0


def test_no_landslide_outcome_catalog(
    tmp_path,
    profile,
    config,
    cutoff,
):

    result = run_landslide_learning(
        profile=profile,
        config=config,
        run_directory=tmp_path,
        as_of=cutoff,
    )

    assert result["status"] == ("AWAITING_VERIFIED_LANDSLIDE_OUTCOMES")

    assert result["scored_candidate_forecast_count"] == 0


def test_environmental_learning_disabled(
    tmp_path,
    profile,
    config,
    cutoff,
):

    disabled = config.model_copy(update={"enable_environmental_learning": False})

    result = run_environmental_learning(
        profile=profile,
        config=disabled,
        run_directory=tmp_path,
        as_of=cutoff,
    )

    assert result["status"] == "DISABLED"


def test_landslide_learning_disabled(
    tmp_path,
    profile,
    config,
    cutoff,
):

    disabled = config.model_copy(update={"enable_landslide_learning": False})

    result = run_landslide_learning(
        profile=profile,
        config=disabled,
        run_directory=tmp_path,
        as_of=cutoff,
    )

    assert result["status"] == "DISABLED"


def test_empty_learning_cycle(
    tmp_path,
    profile,
    config,
):

    report = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    assert report["status"] == ("COMPLETED_NO_LEARNING_EVIDENCE")

    assert not report["learning_evidence_available"]

    assert report["error"] is None


def test_learning_report_saved(
    tmp_path,
    profile,
    config,
):

    report = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    path = tmp_path / report["run_id"] / "learning_report.json"

    assert path.is_file()

    assert load_json(path) == report


def test_learning_report_checksum(
    tmp_path,
    profile,
    config,
):

    report = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    verify_checksum(
        report,
        "learning_report_sha256",
    )


def test_original_inputs_preserved(
    tmp_path,
    profile,
    config,
):

    original = deepcopy(profile)

    run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    assert profile == original


def test_existing_evidence_not_overwritten(
    tmp_path,
):

    path = tmp_path / "report.json"

    write_json(
        path,
        {"original": True},
    )

    with pytest.raises(FileExistsError):
        write_json(
            path,
            {"original": False},
        )

    assert load_json(path) == {"original": True}


def test_previous_learning_run_preserved(
    tmp_path,
    profile,
    config,
):

    first = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    second = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    assert first["run_id"] != second["run_id"]

    assert (tmp_path / first["run_id"]).is_dir()

    assert (tmp_path / second["run_id"]).is_dir()


def test_no_automatic_model_retraining(
    tmp_path,
    profile,
    config,
):

    report = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    assert report["models_retrained"] is False

    assert report["model_promotions_performed"] is False


def test_no_production_authorization(
    tmp_path,
    profile,
    config,
):

    report = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=tmp_path,
    )

    assert report["production_approval"] is False

    assert report["automatic_warning_authorized"] is False
