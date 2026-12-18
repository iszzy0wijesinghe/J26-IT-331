"""Tests for chronological multivariate environmental datasets."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting.environmental_dataset_builder import (
    EVIDENCE_FILENAME,
    FEATURE_FILENAME,
    MANIFEST_FILENAME,
    PROVENANCE_FILENAME,
    export_environmental_dataset,
    file_sha256,
    generate_dataset_origins,
    generate_row_identity,
    row_configuration_identity,
    validate_feature_row,
)

START = datetime(
    2021,
    3,
    1,
    tzinfo=UTC,
)

GROUP_ID = "HH-SITE-RESEARCH"


def at(minutes):

    return START + timedelta(minutes=minutes)


def sample_row(
    origin=START,
    usable=2,
):

    return {
        "environmental_feature_version": ("environmental-features-1.0.0"),
        "group_id": GROUP_ID,
        "scope": "RESEARCH_SITE",
        "target_zone_id": None,
        "forecast_origin": origin.isoformat(),
        "history_start": (origin - timedelta(days=7)).isoformat(),
        "source_origin": "EXTERNAL",
        "assessment_context": "RETROSPECTIVE",
        "data_purpose": "RESEARCH",
        "registry_version": "test-registry",
        "registry_sha256": "a" * 64,
        "spatial_config_sha256": "b" * 64,
        "feature_config_sha256": "c" * 64,
        "replay_policy_sha256": "d" * 64,
        "maximum_age_intervals": 2.0,
        "sensor_count": 2,
        "usable_sensor_count": usable,
        "stale_sensor_count": 0,
        "missing_sensor_count": 2 - usable,
        "degraded_sensor_count": 0,
        "feature_count": 2,
        "feature_schema": ["a", "b"],
        "features": {
            "a": 0.25,
            "b": None,
        },
        "input_event_ids": [
            "EXT:one",
            "EXT:two",
        ],
        "input_event_count": 2,
        "future_target_used": False,
        "model_training_authorized": False,
        "production_approval": False,
    }


@pytest.fixture
def export_arguments(tmp_path):

    members = (
        SimpleNamespace(zone_id="ZONE-01"),
        SimpleNamespace(zone_id="ZONE-02"),
    )

    group = SimpleNamespace(
        group_id=GROUP_ID,
        scope="RESEARCH_SITE",
        target_zone_id=None,
        members=members,
    )

    def snapshot(origin, *, zone_ids):

        return origin

    def transform(origin, *, group_id):

        usable = {
            at(0): 2,
            at(30): 1,
            at(60): 0,
        }.get(origin, 2)

        return sample_row(
            origin,
            usable=usable,
        )

    environment = SimpleNamespace(
        metadata={
            "source_file_sha256": {
                "moisture": "1" * 64,
                "rainfall": "2" * 64,
                "tilt": "3" * 64,
            },
        },
        assumptions=SimpleNamespace(
            summary=lambda: {
                "metadata_status": "PROVISIONAL",
            }
        ),
        replay=SimpleNamespace(
            snapshot=snapshot,
        ),
    )

    builder = SimpleNamespace(
        get_group=lambda group_id: group,
        engineer=SimpleNamespace(
            registry_sha256="a" * 64,
        ),
        resolution={
            "registry_sha256": "a" * 64,
        },
        transform=transform,
    )

    return {
        "environment": environment,
        "builder": builder,
        "group_id": GROUP_ID,
        "start": at(0),
        "end": at(90),
        "stride_seconds": 1800,
        "output_directory": tmp_path / "dataset",
    }


@pytest.fixture
def exported(export_arguments):

    return export_environmental_dataset(**export_arguments)


def read_compressed_rows(path):

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as file:
        return [json.loads(line) for line in file]


def test_chronological_origin_generation():

    result = generate_dataset_origins(
        start=at(0),
        end=at(90),
        stride_seconds=1800,
    )

    assert result == (
        at(0),
        at(30),
        at(60),
    )


def test_end_exclusive():

    result = generate_dataset_origins(
        start=at(0),
        end=at(30),
        stride_seconds=1800,
    )

    assert result == (at(0),)


def test_non_divisible_window():

    result = generate_dataset_origins(
        start=at(0),
        end=at(65),
        stride_seconds=1800,
    )

    assert result == (
        at(0),
        at(30),
        at(60),
    )


def test_invalid_dataset_window():

    with pytest.raises(
        ValueError,
        match="end must be after start",
    ):
        generate_dataset_origins(
            start=at(60),
            end=at(0),
            stride_seconds=1800,
        )


@pytest.mark.parametrize(
    "stride",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_origin_stride(stride):

    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        generate_dataset_origins(
            start=at(0),
            end=at(60),
            stride_seconds=stride,
        )


def test_origin_budget():

    with pytest.raises(
        ValueError,
        match="origin budget exceeded",
    ):
        generate_dataset_origins(
            start=at(0),
            end=at(90),
            stride_seconds=1800,
            maximum_origins=2,
        )


def test_valid_feature_row():

    result = validate_feature_row(
        sample_row(),
        expected_group_id=GROUP_ID,
        expected_origin=START,
    )

    assert result == ("a", "b")


def test_feature_schema_mismatch():

    row = sample_row()

    row["feature_schema"] = ["a", "c"]

    with pytest.raises(
        ValueError,
        match="feature schema mismatch",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
        )


def test_feature_schema_change():

    with pytest.raises(
        ValueError,
        match="schema changed",
    ):
        validate_feature_row(
            sample_row(),
            expected_group_id=GROUP_ID,
            expected_origin=START,
            expected_schema=("a",),
        )


def test_configuration_change():

    row = sample_row()

    identity = row_configuration_identity(row)

    row["feature_config_sha256"] = "e" * 64

    with pytest.raises(
        ValueError,
        match="configuration changed",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
            expected_identity=identity,
        )


def test_wrong_forecast_origin():

    with pytest.raises(
        ValueError,
        match="forecast origin mismatch",
    ):
        validate_feature_row(
            sample_row(),
            expected_group_id=GROUP_ID,
            expected_origin=at(30),
        )


def test_future_target_rejected():

    row = sample_row()

    row["future_target_used"] = True

    with pytest.raises(
        ValueError,
        match="Unexpected environmental row approval",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
        )


def test_duplicate_evidence_rejected():

    row = sample_row()

    row["input_event_ids"] = [
        "EXT:one",
        "EXT:one",
    ]

    with pytest.raises(
        ValueError,
        match="Duplicate input evidence identity",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
        )


def test_evidence_count_mismatch():

    row = sample_row()

    row["input_event_count"] = 3

    with pytest.raises(
        ValueError,
        match="Input evidence count mismatch",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
        )


def test_invalid_sensor_status_counts():

    row = sample_row()

    row["missing_sensor_count"] = 1

    with pytest.raises(
        ValueError,
        match="status count mismatch",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
        )


def test_non_finite_feature_rejected():

    row = sample_row()

    row["features"]["a"] = float("nan")

    with pytest.raises(
        ValueError,
        match="Non-finite",
    ):
        validate_feature_row(
            row,
            expected_group_id=GROUP_ID,
            expected_origin=START,
        )


def test_deterministic_row_identity():

    row = sample_row()

    hashes = {
        "source": "a" * 64,
    }

    assert generate_row_identity(
        row,
        hashes,
    ) == generate_row_identity(
        row,
        hashes,
    )


def test_row_identity_changes_with_features():

    row = sample_row()

    hashes = {
        "source": "a" * 64,
    }

    first = generate_row_identity(
        row,
        hashes,
    )

    row["features"]["a"] = 0.75

    second = generate_row_identity(
        row,
        hashes,
    )

    assert first != second


def test_successful_export(exported):

    assert exported["status"] == "COMPLETED"

    assert exported["row_count"] == 3

    assert exported["feature_count"] == 2


def test_compressed_feature_rows(
    exported,
    export_arguments,
):

    path = export_arguments["output_directory"] / FEATURE_FILENAME

    rows = read_compressed_rows(path)

    assert len(rows) == 3

    assert rows[0]["feature_values"] == [
        0.25,
        None,
    ]

    assert exported["feature_schema"] == [
        "a",
        "b",
    ]


def test_evidence_catalog_deduplication(
    exported,
    export_arguments,
):

    path = export_arguments["output_directory"] / EVIDENCE_FILENAME

    evidence = read_compressed_rows(path)

    assert len(evidence) == 2

    assert exported["unique_evidence_count"] == 2

    assert exported["total_evidence_references"] == 6


def test_provenance_can_be_reconstructed(
    exported,
    export_arguments,
):

    directory = export_arguments["output_directory"]

    catalog = {
        item["event_index"]: item["event_id"]
        for item in read_compressed_rows(directory / EVIDENCE_FILENAME)
    }

    provenance = read_compressed_rows(directory / PROVENANCE_FILENAME)

    for row in provenance:
        identifiers = [catalog[index] for index in row["input_event_indices"]]

        assert identifiers == [
            "EXT:one",
            "EXT:two",
        ]

    assert len(provenance) == exported["row_count"]


def test_partial_data_retained(exported):

    assert exported["all_sensors_usable_rows"] == 1

    assert exported["partial_sensors_usable_rows"] == 1

    assert exported["no_sensors_usable_rows"] == 1

    assert exported["row_count"] == 3


def test_feature_presence_statistics(exported):

    assert exported["feature_presence_counts"] == {
        "a": 3,
        "b": 0,
    }


def test_file_hashes(
    exported,
    export_arguments,
):

    directory = export_arguments["output_directory"]

    for filename, entry in exported["files"].items():
        assert file_sha256(directory / filename) == entry["sha256"]


def test_existing_output_directory_rejected(
    export_arguments,
):

    export_arguments["output_directory"].mkdir()

    with pytest.raises(
        FileExistsError,
        match="already exists",
    ):
        export_environmental_dataset(**export_arguments)


def test_evidence_reference_budget(
    export_arguments,
):

    export_arguments["maximum_evidence_references"] = 3

    with pytest.raises(
        ValueError,
        match="reference budget exceeded",
    ):
        export_environmental_dataset(**export_arguments)

    manifest = json.loads(
        (export_arguments["output_directory"] / MANIFEST_FILENAME).read_text(encoding="utf-8")
    )

    assert manifest["status"] == "FAILED"

    assert manifest["completed_rows"] == 1


def test_deterministic_dataset_identity(
    exported,
    export_arguments,
    tmp_path,
):

    export_arguments["output_directory"] = tmp_path / "second-dataset"

    second = export_environmental_dataset(**export_arguments)

    assert second["dataset_sha256"] == (exported["dataset_sha256"])


def test_no_training_or_production_approval(exported):

    assert exported["future_targets_included"] is False

    assert exported["landslide_labels_included"] is False

    assert exported["model_training_authorized"] is False

    assert exported["production_approval"] is False
