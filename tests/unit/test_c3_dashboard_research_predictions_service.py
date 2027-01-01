"""Tests for the archived C3 prediction analysis service."""

from __future__ import annotations

import gzip
import json
import math
from datetime import date

import pytest

from components.c3_forecasting.api import (
    dashboard_research_predictions_service as service,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
)


def prediction_record(**overrides):

    record = {
        "sensor_instance_id": "TEST-SM-01",
        "zone_id": "TEST-ZONE",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "horizon_seconds": 3600,
        "partition": "TEST",
        "selected_strategy": "ML",
        "selected_model": "ridge",
        "row_id": "prediction-1",
        "forecast_origin": "2021-12-10T06:00:00+00:00",
        "target_at": "2021-12-10T07:00:00+00:00",
        "actual_available_at": "2021-12-10T07:00:00+00:00",
        "actual_observation_id": "EXT:observation-1",
        "actual_value": 1.0,
        "predicted_value": 1.2,
        "prediction_error": 0.2,
        "persistence_prediction": 1.5,
        "production_approval": False,
    }

    record.update(overrides)

    return record


def compressed_archive(records):

    raw = "".join(json.dumps(record) + "\n" for record in records).encode("utf-8")

    return gzip.compress(raw)


def read_records(
    records,
    **kwargs,
):

    parameters = {
        "sensor_instance_id": "TEST-SM-01",
        "zone_id": "TEST-ZONE",
        "canonical_unit": "fraction",
        "horizon_seconds": 3600,
    }

    parameters.update(kwargs)

    return service.read_prediction_records(
        compressed_archive(records),
        **parameters,
    )


@pytest.fixture
def archive():

    return [
        prediction_record(
            row_id="prediction-1",
            actual_value=0.0,
            predicted_value=0.0,
            persistence_prediction=0.0,
        ),
        prediction_record(
            row_id="prediction-2",
            forecast_origin="2021-12-11T06:00:00+00:00",
            target_at="2021-12-11T07:00:00+00:00",
            actual_value=1.0,
            predicted_value=1.2,
            persistence_prediction=1.5,
        ),
        prediction_record(
            row_id="prediction-3",
            forecast_origin="2021-12-12T06:00:00+00:00",
            target_at="2021-12-12T07:00:00+00:00",
            actual_value=2.0,
            predicted_value=None,
            persistence_prediction=1.7,
            prediction_error=None,
        ),
    ]


@pytest.fixture
def dashboard_archive(
    tmp_path,
    monkeypatch,
    archive,
):

    directory = tmp_path / "hh_environmental_ml_20261219_025401_444753_06154f0c"

    directory.mkdir()

    capability = {
        "sensors": [
            {
                "sensor_instance_id": "TEST-SM-01",
                "zone_id": "TEST-ZONE",
                "canonical_unit": "fraction",
                "planned_horizons_seconds": [3600],
            },
        ],
    }

    test = {
        "total_test_targets": 3,
    }

    identity = {
        "test_prediction_sha256": "a" * 64,
    }

    monkeypatch.setattr(
        service,
        "find_latest_evaluated_run",
        lambda root: directory,
    )

    monkeypatch.setattr(
        service,
        "load_independent_evidence",
        lambda path: (
            capability,
            test,
            {},
            identity,
        ),
    )

    monkeypatch.setattr(
        service,
        "read_artifact",
        lambda *args, **kwargs: (
            compressed_archive(archive),
            identity["test_prediction_sha256"],
        ),
    )

    return tmp_path


def test_archive_records_loaded(archive):

    records, count = read_records(archive)

    assert count == 3
    assert len(records) == 3


def test_zero_prediction_preserved():

    records, _ = read_records(
        [
            prediction_record(
                actual_value=0.0,
                predicted_value=0.0,
            ),
        ]
    )

    assert records[0]["predicted_value"] == 0.0
    assert records[0]["scored"] is True


def test_missing_prediction_preserved():

    records, _ = read_records(
        [
            prediction_record(
                predicted_value=None,
            ),
        ]
    )

    assert records[0]["predicted_value"] is None
    assert records[0]["absolute_error"] is None
    assert records[0]["scored"] is False


def test_missing_actual_not_scored():

    records, _ = read_records(
        [
            prediction_record(
                actual_value=None,
            ),
        ]
    )

    assert records[0]["scored"] is False


def test_sensor_filter():

    records, count = read_records(
        [
            prediction_record(),
            prediction_record(
                sensor_instance_id="OTHER-SENSOR",
            ),
        ]
    )

    assert count == 2
    assert len(records) == 1


def test_zone_filter():

    records, _ = read_records(
        [
            prediction_record(),
            prediction_record(
                zone_id="OTHER-ZONE",
            ),
        ]
    )

    assert len(records) == 1


def test_horizon_filter():

    records, _ = read_records(
        [
            prediction_record(),
            prediction_record(
                horizon_seconds=7200,
            ),
        ]
    )

    assert len(records) == 1


def test_inclusive_date_filter(archive):

    records, _ = read_records(
        archive,
        start_date=date(2021, 12, 11),
        end_date=date(2021, 12, 11),
    )

    assert len(records) == 1
    assert records[0]["row_id"] == "prediction-2"


def test_empty_date_window(archive):

    records, _ = read_records(
        archive,
        start_date=date(2022, 1, 1),
    )

    assert records == []


def test_mae_calculation(archive):

    records, _ = read_records(archive)

    metrics = service.calculate_metrics(records)

    assert metrics["mae"] == pytest.approx(0.1)


def test_rmse_calculation(archive):

    records, _ = read_records(archive)

    metrics = service.calculate_metrics(records)

    assert metrics["rmse"] == pytest.approx(math.sqrt(0.02))


def test_bias_calculation(archive):

    records, _ = read_records(archive)

    metrics = service.calculate_metrics(records)

    assert metrics["bias"] == pytest.approx(0.1)


def test_coverage_calculation(archive):

    records, _ = read_records(archive)

    metrics = service.calculate_metrics(records)

    assert metrics["scored_record_count"] == 2
    assert metrics["unscored_record_count"] == 1

    assert metrics["archived_record_coverage"] == (pytest.approx(2 / 3))


def test_matched_baseline_improvement(archive):

    records, _ = read_records(archive)

    metrics = service.calculate_metrics(records)

    assert metrics["matched_baseline_count"] == 2

    assert metrics["matched_persistence_mae"] == (pytest.approx(0.25))

    assert metrics["matched_persistence_improvement_percent"] == pytest.approx(60.0)


def test_zero_baseline_improvement_undefined():

    records, _ = read_records(
        [
            prediction_record(
                actual_value=1.0,
                persistence_prediction=1.0,
            ),
        ]
    )

    result = service.calculate_metrics(records)

    assert result["matched_persistence_improvement_percent"] is None


def test_missing_baseline_excluded():

    records, _ = read_records(
        [
            prediction_record(
                persistence_prediction=None,
            ),
        ]
    )

    result = service.calculate_metrics(records)

    assert result["scored_record_count"] == 1
    assert result["matched_baseline_count"] == 0


def test_empty_metrics():

    result = service.calculate_metrics([])

    assert result["mae"] is None
    assert result["rmse"] is None
    assert result["bias"] is None


def test_wrong_partition_rejected():

    with pytest.raises(DashboardIntegrityError):
        read_records(
            [
                prediction_record(
                    partition="VALIDATION",
                ),
            ]
        )


def test_unexpected_approval_rejected():

    with pytest.raises(DashboardIntegrityError):
        read_records(
            [
                prediction_record(
                    production_approval=True,
                ),
            ]
        )


def test_wrong_unit_rejected():

    with pytest.raises(DashboardIntegrityError):
        read_records(
            [
                prediction_record(
                    canonical_unit="mm",
                ),
            ]
        )


def test_duplicate_prediction_rejected():

    with pytest.raises(DashboardIntegrityError):
        read_records(
            [
                prediction_record(),
                prediction_record(),
            ]
        )


def test_incorrect_horizon_rejected():

    with pytest.raises(DashboardIntegrityError):
        read_records(
            [
                prediction_record(
                    target_at="2021-12-10T09:00:00+00:00",
                ),
            ]
        )


@pytest.mark.parametrize(
    "value",
    [
        True,
        "0.5",
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_invalid_numeric_value(value):

    with pytest.raises(DashboardIntegrityError):
        read_records(
            [
                prediction_record(
                    predicted_value=value,
                ),
            ]
        )


def test_successful_prediction_page(dashboard_archive):

    result = service.build_prediction_page(
        research_root=dashboard_archive,
        sensor_instance_id="TEST-SM-01",
        horizon_seconds=3600,
    )

    assert result["status"] == ("RESEARCH_PREDICTIONS_AVAILABLE")

    assert result["artifact_consistency_verified"] is True


def test_pagination(dashboard_archive):

    result = service.build_prediction_page(
        research_root=dashboard_archive,
        sensor_instance_id="TEST-SM-01",
        horizon_seconds=3600,
        limit=1,
        offset=1,
    )

    assert result["total_matching_records"] == 3
    assert result["returned_record_count"] == 1
    assert result["has_more"] is True

    assert result["records"][0]["row_id"] == ("prediction-2")


def test_metrics_not_limited_by_page(dashboard_archive):

    result = service.build_prediction_page(
        research_root=dashboard_archive,
        sensor_instance_id="TEST-SM-01",
        horizon_seconds=3600,
        limit=1,
    )

    assert result["returned_record_count"] == 1

    assert result["metrics"]["archived_record_count"] == 3

    assert result["metrics"]["mae"] == pytest.approx(0.1)


def test_unsupported_horizon(dashboard_archive):

    result = service.build_prediction_page(
        research_root=dashboard_archive,
        sensor_instance_id="TEST-SM-01",
        horizon_seconds=86400,
    )

    assert result["status"] == "UNSUPPORTED_HORIZON"
    assert result["records"] == []


def test_unknown_sensor(dashboard_archive):

    result = service.build_prediction_page(
        research_root=dashboard_archive,
        sensor_instance_id="UNKNOWN",
        horizon_seconds=3600,
    )

    assert result["status"] == "NO_MATCHING_SENSOR"


def test_research_run_mismatch(dashboard_archive):

    with pytest.raises(DashboardIntegrityError):
        service.build_prediction_page(
            research_root=dashboard_archive,
            sensor_instance_id="TEST-SM-01",
            horizon_seconds=3600,
            run_id="different-run",
        )


@pytest.mark.parametrize(
    "limit",
    [0, 501],
)
def test_invalid_page_limit(
    dashboard_archive,
    limit,
):

    with pytest.raises(ValueError):
        service.build_prediction_page(
            research_root=dashboard_archive,
            sensor_instance_id="TEST-SM-01",
            horizon_seconds=3600,
            limit=limit,
        )


def test_no_operational_authorization(dashboard_archive):

    result = service.build_prediction_page(
        research_root=dashboard_archive,
        sensor_instance_id="TEST-SM-01",
        horizon_seconds=3600,
    )

    assert result["new_forecasts_generated"] is False
    assert result["models_retrained"] is False
    assert result["automatic_warning_authorized"] is False
    assert result["production_approval"] is False
