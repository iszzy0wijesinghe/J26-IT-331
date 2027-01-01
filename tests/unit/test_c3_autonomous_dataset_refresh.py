"""Tests for automatic GeoNex C3 dataset refresh."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting import (
    autonomous_dataset_refresh as refresh,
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

    return refresh.load_autonomous_dataset_refresh_config()


@pytest.fixture
def cutoff():

    return datetime(
        2026,
        12,
        20,
        12,
        30,
        tzinfo=UTC,
    )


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
            "live_snapshots": str(tmp_path / "live"),
            "operational_datasets": str(tmp_path / "datasets"),
        },
    }


def seal(
    document,
    field,
):

    document.pop(
        field,
        None,
    )

    document[field] = canonical_sha256(document)

    return document


def make_empty_dataset():

    return seal(
        {
            "dataset_version": ("operational-dataset-1.0.0"),
            "source_origin": "PHYSICAL_DEMO",
            "status": "NO_PRIMARY_SENSORS",
            "planned_example_count": 0,
            "available_example_count": 0,
            "feature_snapshot_count": 0,
            "feature_snapshots": [],
            "examples": [],
            "production_approval": False,
        },
        "dataset_sha256",
    )


def make_empty_split(dataset):

    return seal(
        {
            "split_version": ("operational-dataset-split-1.0.0"),
            "source_origin": "PHYSICAL_DEMO",
            "status": "NO_ELIGIBLE_SPLIT_GROUPS",
            "parent_dataset_sha256": dataset["dataset_sha256"],
            "sufficient_split_group_count": 0,
            "production_approval": False,
        },
        "split_sha256",
    )


@pytest.fixture
def mock_empty_dataset_pipeline(monkeypatch):

    def fake_dataset_reader(**kwargs):

        return make_empty_dataset()

    def fake_splitter(*, dataset, config):

        return make_empty_split(dataset)

    monkeypatch.setattr(
        refresh,
        "read_fresh_environmental_dataset",
        fake_dataset_reader,
    )

    monkeypatch.setattr(
        refresh,
        "build_operational_dataset_split",
        fake_splitter,
    )


def test_default_configuration(config):

    assert config.policy_version == "1.0.0"

    assert config.maximum_origins == 500

    assert 86400 in (config.candidate_horizons_seconds)


@pytest.mark.parametrize(
    "horizons",
    [
        [0],
        [-1],
        [3600, 3600],
        [True],
        [],
    ],
)
def test_invalid_candidate_horizons(
    config,
    horizons,
):

    data = config.model_dump()

    data["candidate_horizons_seconds"] = horizons

    with pytest.raises(ValidationError):
        type(config).model_validate(data)


def test_origin_limit_validation(config):

    data = config.model_dump()

    data["maximum_origins"] = 1

    with pytest.raises(ValidationError):
        type(config).model_validate(data)


def test_historical_window_length(
    config,
    cutoff,
):

    start, end = refresh.build_historical_window(
        cutoff=cutoff,
        config=config,
    )

    assert (end - start).total_seconds() == (config.historical_window_seconds)


def test_longest_horizon_matures(
    config,
    cutoff,
):

    _, end = refresh.build_historical_window(
        cutoff=cutoff,
        config=config,
    )

    assert (end + timedelta(seconds=max(config.candidate_horizons_seconds))) <= cutoff


def test_origin_grid_alignment(
    config,
    cutoff,
):

    _, end = refresh.build_historical_window(
        cutoff=cutoff,
        config=config,
    )

    assert (int(end.timestamp()) % config.forecast_origin_stride_seconds) == 0


def test_dynamic_longer_horizon(
    config,
    cutoff,
):

    updated = config.model_copy(
        update={
            "candidate_horizons_seconds": [
                86400,
                604800,
                2592000,
            ]
        }
    )

    start, end = refresh.build_historical_window(
        cutoff=cutoff,
        config=updated,
    )

    assert start < end

    assert (end + timedelta(days=30)) <= cutoff


def test_naive_cutoff_rejected():

    with pytest.raises(ValueError):
        refresh.normalize_cutoff(
            datetime(
                2026,
                12,
                20,
            )
        )


def test_future_cutoff_rejected():

    with pytest.raises(ValueError):
        refresh.normalize_cutoff(datetime.now(UTC) + timedelta(days=1))


def test_valid_dataset_pair():

    dataset = make_empty_dataset()

    split = make_empty_split(dataset)

    refresh.verify_dataset_pair(
        dataset=dataset,
        split=split,
        source_origin="PHYSICAL_DEMO",
        split_checksum_field="split_sha256",
    )


def test_invalid_dataset_parent():

    dataset = make_empty_dataset()

    split = make_empty_split(dataset)

    split["parent_dataset_sha256"] = "a" * 64

    seal(
        split,
        "split_sha256",
    )

    with pytest.raises(
        ValueError,
        match="parent mismatch",
    ):
        refresh.verify_dataset_pair(
            dataset=dataset,
            split=split,
            source_origin="PHYSICAL_DEMO",
            split_checksum_field="split_sha256",
        )


def test_dataset_source_mismatch():

    dataset = make_empty_dataset()

    split = make_empty_split(dataset)

    with pytest.raises(ValueError):
        refresh.verify_dataset_pair(
            dataset=dataset,
            split=split,
            source_origin="SIMULATED",
            split_checksum_field="split_sha256",
        )


def test_dataset_tampering_rejected():

    dataset = make_empty_dataset()

    split = make_empty_split(dataset)

    dataset["available_example_count"] = 999

    with pytest.raises(ValueError):
        refresh.verify_dataset_pair(
            dataset=dataset,
            split=split,
            source_origin="PHYSICAL_DEMO",
            split_checksum_field="split_sha256",
        )


def test_pair_publication(tmp_path):

    dataset = make_empty_dataset()

    split = make_empty_split(dataset)

    dataset_path = tmp_path / "dataset.json"

    split_path = tmp_path / "split.json"

    result = refresh.publish_dataset_pair(
        dataset=dataset,
        split=split,
        dataset_path=dataset_path,
        split_path=split_path,
        source_origin="PHYSICAL_DEMO",
        split_checksum_field="split_sha256",
    )

    assert dataset_path.is_file()

    assert split_path.is_file()

    assert result["dataset_sha256"] == (dataset["dataset_sha256"])


def test_existing_pair_not_overwritten(
    tmp_path,
):

    dataset = make_empty_dataset()

    split = make_empty_split(dataset)

    dataset_path = tmp_path / "dataset.json"

    split_path = tmp_path / "split.json"

    refresh.write_json(
        dataset_path,
        {"original": True},
    )

    with pytest.raises(FileExistsError):
        refresh.publish_dataset_pair(
            dataset=dataset,
            split=split,
            dataset_path=dataset_path,
            split_path=split_path,
            source_origin="PHYSICAL_DEMO",
            split_checksum_field="split_sha256",
        )

    assert load_json(dataset_path) == {"original": True}


def test_missing_landslide_outcomes(
    tmp_path,
    profile,
    config,
    cutoff,
):

    result = refresh.refresh_landslide_dataset(
        profile=profile,
        config=config,
        environmental_dataset=make_empty_dataset(),
        outcome_report_path=None,
        cutoff=cutoff,
        dataset_directory=tmp_path,
        report_directory=tmp_path,
        run_id="test",
    )

    assert result["status"] == ("AWAITING_VERIFIED_LANDSLIDE_OUTCOMES")

    assert result["candidate_example_count"] == 0


def test_landslide_refresh_disabled(
    tmp_path,
    profile,
    config,
    cutoff,
):

    disabled = config.model_copy(update={"enable_landslide_dataset_refresh": False})

    result = refresh.refresh_landslide_dataset(
        profile=profile,
        config=disabled,
        environmental_dataset=make_empty_dataset(),
        outcome_report_path=None,
        cutoff=cutoff,
        dataset_directory=tmp_path,
        report_directory=tmp_path,
        run_id="test",
    )

    assert result["status"] == "DISABLED"


def test_empty_refresh_cycle(
    tmp_path,
    profile,
    config,
    cutoff,
    mock_empty_dataset_pipeline,
):

    report = refresh.run_autonomous_dataset_refresh(
        profile=profile,
        config=config,
        cutoff=cutoff,
        run_root=tmp_path / "runs",
    )

    assert report["status"] == ("COMPLETED_NO_ELIGIBLE_TRAINING_GROUPS")

    assert report["refreshed_dataset_count"] == 1

    assert report["eligible_split_group_count"] == 0

    assert report["error"] is None


def test_refresh_report_integrity(
    tmp_path,
    profile,
    config,
    cutoff,
    mock_empty_dataset_pipeline,
):

    report = refresh.run_autonomous_dataset_refresh(
        profile=profile,
        config=config,
        cutoff=cutoff,
        run_root=tmp_path / "runs",
    )

    verify_checksum(
        report,
        "refresh_report_sha256",
    )


def test_refresh_report_persisted(
    tmp_path,
    profile,
    config,
    cutoff,
    mock_empty_dataset_pipeline,
):

    report = refresh.run_autonomous_dataset_refresh(
        profile=profile,
        config=config,
        cutoff=cutoff,
        run_root=tmp_path / "runs",
    )

    path = tmp_path / "runs" / report["run_id"] / "dataset_refresh_report.json"

    assert path.is_file()

    assert load_json(path) == report


def test_refresh_failure_reported(
    tmp_path,
    profile,
    config,
    cutoff,
    monkeypatch,
):

    def failed_reader(**kwargs):

        raise RuntimeError("Example database read failure")

    monkeypatch.setattr(
        refresh,
        "read_fresh_environmental_dataset",
        failed_reader,
    )

    report = refresh.run_autonomous_dataset_refresh(
        profile=profile,
        config=config,
        cutoff=cutoff,
        run_root=tmp_path / "runs",
    )

    assert report["status"] == "FAILED"

    assert report["refreshed_dataset_count"] == 0

    assert "database read failure" in (report["error"])


def test_no_models_trained_during_refresh(
    tmp_path,
    profile,
    config,
    cutoff,
    mock_empty_dataset_pipeline,
):

    report = refresh.run_autonomous_dataset_refresh(
        profile=profile,
        config=config,
        cutoff=cutoff,
        run_root=tmp_path / "runs",
    )

    assert report["models_trained"] is False

    assert report["golden_observations_modified"] is False

    assert report["production_approval"] is False
