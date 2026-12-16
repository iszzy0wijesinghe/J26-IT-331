"""Tests for retrospective C3 feature and dataset generation."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.external_dataset_adapter import (
    ExternalDatasetAdapter,
)
from components.c3_forecasting.external_dataset_config import (
    ExternalDatasetConfig,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.replay_config import (
    ReplayConfig,
    load_replay_config,
)
from components.c3_forecasting.replay_features import (
    REPLAY_FEATURE_VERSION,
    ReplayFeatureEngineer,
)
from components.c3_forecasting.research_dataset_builder import (
    ResearchDatasetBuilder,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums import SourceOrigin

ORIGIN = datetime(
    2025,
    1,
    1,
    8,
    30,
    tzinfo=UTC,
)

IMPORT_TIME = datetime(
    2026,
    12,
    16,
    tzinfo=UTC,
)

CUTOFF = ORIGIN + timedelta(hours=2)

ZONE = "EXT-RESEARCH-Z01"

SENSOR = "EXT-SM-001"


def make_registry():

    data = load_sensor_registry().model_dump()

    data["registry_version"] = "research-test-v1"

    data["sensors"] = [
        {
            "zone_id": ZONE,
            "sensor_instance_id": SENSOR,
            "device_id": "EXT-STATION-001",
            "family": "soil_moisture",
            "input_unit": "%",
            "calibration_version": "test-v1",
        },
        {
            "zone_id": ZONE,
            "sensor_instance_id": "EXT-RAIN-001",
            "device_id": "EXT-STATION-001",
            "family": "rainfall_intensity",
            "input_unit": "mm/h",
            "calibration_version": "test-v1",
        },
    ]

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_mapping():

    return ExternalDatasetConfig.model_validate(
        {
            "mapping_version": "1.0.0",
            "dataset_id": "ARTIFICIAL-RESEARCH-TEST",
            "dataset_name": "Research builder fixture",
            "source_reference": ("ARTIFICIAL_TEST_FIXTURE"),
            "timestamp_column": "timestamp",
            "timestamp_format": "%Y-%m-%d %H:%M:%S",
            "source_timezone": "UTC",
            "sensors": [
                {
                    "value_column": "moisture",
                    "zone_id": ZONE,
                    "sensor_instance_id": SENSOR,
                    "device_id": "EXT-STATION-001",
                    "input_unit": "%",
                },
                {
                    "value_column": "rainfall",
                    "zone_id": ZONE,
                    "sensor_instance_id": ("EXT-RAIN-001"),
                    "device_id": "EXT-STATION-001",
                    "input_unit": "mm/h",
                },
            ],
        }
    )


def make_replay_config(**overrides):

    data = load_replay_config().model_dump()

    data["candidate_horizons_seconds"] = [
        900,
        1800,
        3600,
    ]

    data.update(overrides)

    return ReplayConfig.model_validate(data)


@pytest.fixture
def registry():

    return make_registry()


@pytest.fixture
def ingested(tmp_path, registry):

    path = tmp_path / "historical.csv"

    path.write_text(
        "timestamp,moisture,rainfall\n"
        "2025-01-01 08:00:00,45,5\n"
        "2025-01-01 08:15:00,50,10\n"
        "2025-01-01 08:30:00,58,20\n"
        "2025-01-01 08:45:45,62,25\n"
        "2025-01-01 09:00:00,70,15\n"
        "2025-01-01 09:15:00,150,0\n",
        encoding="utf-8",
    )

    return ExternalDatasetAdapter(
        registry=registry,
        config=make_mapping(),
    ).ingest(
        path,
        imported_at=IMPORT_TIME,
    )


@pytest.fixture
def replay(ingested):

    return HistoricalReplayEngine(
        [ingested],
        config=make_replay_config(),
    )


@pytest.fixture
def snapshot(replay):

    return replay.snapshot(ORIGIN)


@pytest.fixture
def rows(registry, snapshot):

    return ReplayFeatureEngineer(registry).transform(snapshot)


@pytest.fixture
def dataset(registry, replay):

    return ResearchDatasetBuilder(
        replay=replay,
        registry=registry,
    ).build(
        start_time=ORIGIN,
        end_time=ORIGIN + timedelta(minutes=1),
        label_cutoff=CUTOFF,
    )


def moisture_row(rows):

    return next(row for row in rows if row.family == "soil_moisture")


def moisture_examples(dataset):

    return [example for example in dataset.examples if example.family == "soil_moisture"]


def test_feature_rows_created(rows):

    assert len(rows) == 2


def test_latest_value(rows):

    row = moisture_row(rows)

    assert row.features["latest_value"] == (pytest.approx(0.58))


def test_previous_value(rows):

    row = moisture_row(rows)

    assert row.features["previous_value"] == (pytest.approx(0.50))


def test_no_double_normalization(rows):

    row = moisture_row(rows)

    assert row.features["latest_value"] > 0.5


def test_latest_measurement_age(rows):

    row = moisture_row(rows)

    assert row.features["latest_value_age_seconds"] == 0.0


def test_change_per_hour(rows):

    row = moisture_row(rows)

    assert row.features["change_per_hour"] == pytest.approx(0.32)


def test_rolling_mean(rows):

    row = moisture_row(rows)

    assert row.features["w3600s_mean"] == pytest.approx(0.51)


def test_eligible_count(rows):

    row = moisture_row(rows)

    assert row.features["eligible_evidence_count"] == 3


def test_no_fabricated_quality_score(rows):

    row = moisture_row(rows)

    assert row.features["mean_eligible_quality"] is None


def test_replay_feature_version(rows):

    assert all(row.feature_version == REPLAY_FEATURE_VERSION for row in rows)


def test_external_source_preserved(rows):

    assert all(row.source_origin == SourceOrigin.EXTERNAL for row in rows)


def test_future_feature_evidence_rejected(
    registry,
    snapshot,
):

    history = snapshot.histories[0]

    points = list(history.points)

    points[-1] = replace(
        points[-1],
        assumed_available_at=(ORIGIN + timedelta(seconds=60)),
    )

    modified_history = replace(
        history,
        points=tuple(points),
    )

    modified_snapshot = replace(
        snapshot,
        histories=(modified_history,),
    )

    with pytest.raises(ValueError):
        ReplayFeatureEngineer(registry).transform(modified_snapshot)


def test_research_dataset_created(dataset):

    assert dataset.total_examples == 4


def test_multi_horizon_examples(dataset):

    examples = moisture_examples(dataset)

    assert [example.requested_horizon_seconds for example in examples] == [900, 1800]


def test_irregular_target_preserved(dataset):

    example = moisture_examples(dataset)[0]

    assert example.requested_horizon_seconds == 900

    assert example.actual_horizon_seconds == 945

    assert example.alignment_error_seconds == 45

    assert example.target_value == pytest.approx(0.62)


def test_exact_target_preserved(dataset):

    example = moisture_examples(dataset)[1]

    assert example.alignment_error_seconds == 0

    assert example.target_value == pytest.approx(0.70)


def test_actual_import_timestamp_preserved(dataset):

    example = moisture_examples(dataset)[0]

    assert example.target_imported_at == IMPORT_TIME

    assert example.target_imported_at > example.forecast_origin


def test_target_search_maturity(dataset):

    example = moisture_examples(dataset)[0]

    assert example.target_search_mature_at == (ORIGIN + timedelta(seconds=1020))


def test_no_alignment_metadata_in_features(dataset):

    for example in dataset.examples:
        assert "actual_horizon_seconds" not in example.features

        assert "alignment_error_seconds" not in example.features

        assert "target_value" not in example.features


def test_requested_horizon_feature(dataset):

    for example in dataset.examples:
        assert example.features["horizon_seconds"] == example.requested_horizon_seconds


def test_cross_sensor_context(dataset):

    example = moisture_examples(dataset)[0]

    assert example.features["context__rainfall_intensity__mean"] == pytest.approx(20.0)


def test_cross_sensor_provenance(dataset):

    example = moisture_examples(dataset)[0]

    assert len(example.input_observation_ids) == 6


def test_target_not_in_inputs(dataset):

    assert all(
        example.target_observation_id not in example.input_observation_ids
        for example in dataset.examples
    )


def test_missing_future_targets_skipped(dataset):

    assert dataset.skipped_reasons["no_eligible_target"] == 2


def test_research_context_preserved(dataset):

    assert dataset.source_origin == SourceOrigin.EXTERNAL

    assert dataset.assessment_context == "RETROSPECTIVE"

    assert dataset.production_approval is False


def test_insufficient_history(
    registry,
    ingested,
):

    replay = HistoricalReplayEngine(
        [ingested],
        config=make_replay_config(minimum_eligible_history_points=10),
    )

    dataset = ResearchDatasetBuilder(
        replay=replay,
        registry=registry,
    ).build(
        start_time=ORIGIN,
        end_time=ORIGIN + timedelta(minutes=1),
        label_cutoff=CUTOFF,
    )

    assert dataset.total_examples == 0

    assert dataset.skipped_reasons["insufficient_history"] == 2


def test_registry_hash_mismatch(replay):

    registry = make_registry()

    data = registry.config.model_dump()

    data["registry_version"] = "changed-version"

    changed = SensorRegistry(SensorRegistryConfig.model_validate(data))

    with pytest.raises(ValueError):
        ResearchDatasetBuilder(
            replay=replay,
            registry=changed,
        )


def test_example_limit(registry, replay):

    builder = ResearchDatasetBuilder(
        replay=replay,
        registry=registry,
        maximum_examples=1,
    )

    with pytest.raises(ValueError):
        builder.build(
            start_time=ORIGIN,
            end_time=ORIGIN + timedelta(minutes=1),
            label_cutoff=CUTOFF,
        )


def test_invalid_target_metadata_rejected(dataset):

    example = dataset.examples[0]

    with pytest.raises(ValueError):
        replace(
            example,
            actual_horizon_seconds=1.0,
        )


def test_dataset_summary(dataset):

    summary = dataset.summary()

    assert summary["total_examples"] == 4

    assert summary["exact_targets"] == 2

    assert summary["irregular_targets"] == 2

    assert summary["production_approval"] is False

    json.dumps(summary, allow_nan=False)
