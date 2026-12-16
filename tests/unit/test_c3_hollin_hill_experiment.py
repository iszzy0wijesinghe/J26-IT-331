"""Tests for bounded Hollin Hill research experiments."""

import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
from test_c3_research_training import (
    make_research_dataset,
)

from components.c3_forecasting.hollin_hill_experiment import (
    DEFAULT_END,
    DEFAULT_START,
    estimate_workload,
    evaluate_research_dataset,
    parse_utc_datetime,
    run_hollin_hill_experiment,
    validate_experiment_window,
    write_report,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)


def test_default_experiment_window():

    validate_experiment_window(
        DEFAULT_START,
        DEFAULT_END,
    )

    assert (DEFAULT_END - DEFAULT_START).days == 30


def test_reversed_window_rejected():

    with pytest.raises(
        ValueError,
        match="start must precede",
    ):
        validate_experiment_window(
            DEFAULT_END,
            DEFAULT_START,
        )


def test_empty_window_rejected():

    with pytest.raises(ValueError):
        validate_experiment_window(
            DEFAULT_START,
            DEFAULT_START,
        )


def test_naive_timestamp_rejected():

    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):
        validate_experiment_window(
            datetime(2021, 6, 1),
            DEFAULT_END,
        )


def test_pilot_origin_count():

    workload = estimate_workload(
        start_time=DEFAULT_START,
        end_time=DEFAULT_END,
        stride_seconds=3600,
        sensor_count=5,
        horizon_count=6,
    )

    assert workload["forecast_origins"] == 720


def test_pilot_example_count():

    workload = estimate_workload(
        start_time=DEFAULT_START,
        end_time=DEFAULT_END,
        stride_seconds=3600,
        sensor_count=5,
        horizon_count=6,
    )

    assert workload["maximum_possible_examples"] == 21600


def test_potential_model_groups():

    workload = estimate_workload(
        start_time=DEFAULT_START,
        end_time=DEFAULT_END,
        stride_seconds=3600,
        sensor_count=5,
        horizon_count=6,
    )

    assert workload["potential_model_groups"] == 30


def test_half_hour_stride():

    workload = estimate_workload(
        start_time=DEFAULT_START,
        end_time=DEFAULT_END,
        stride_seconds=1800,
        sensor_count=5,
        horizon_count=6,
    )

    assert workload["forecast_origins"] == 1440

    assert workload["maximum_possible_examples"] == 43200


def test_partial_interval_origin_count():

    workload = estimate_workload(
        start_time=DEFAULT_START,
        end_time=(DEFAULT_START + timedelta(seconds=3601)),
        stride_seconds=3600,
        sensor_count=1,
        horizon_count=1,
    )

    assert workload["forecast_origins"] == 2


@pytest.mark.parametrize(
    "stride",
    [0, -1, True],
)
def test_invalid_stride(stride):

    with pytest.raises(ValueError):
        estimate_workload(
            start_time=DEFAULT_START,
            end_time=DEFAULT_END,
            stride_seconds=stride,
            sensor_count=5,
            horizon_count=6,
        )


def test_parse_explicit_utc():

    result = parse_utc_datetime("2021-06-01T00:00:00+00:00")

    assert result == DEFAULT_START

    assert result.tzinfo == UTC


def test_convert_timezone_to_utc():

    result = parse_utc_datetime("2021-06-01T05:30:00+05:30")

    assert result == DEFAULT_START


def test_parse_naive_timestamp_rejected():

    with pytest.raises(ValueError):
        parse_utc_datetime("2021-06-01T00:00:00")


def test_equivalent_timezone_workload():

    sri_lanka_offset = timezone(
        timedelta(
            hours=5,
            minutes=30,
        )
    )

    workload = estimate_workload(
        start_time=DEFAULT_START.astimezone(sri_lanka_offset),
        end_time=DEFAULT_END,
        stride_seconds=3600,
        sensor_count=5,
        horizon_count=6,
    )

    assert workload["forecast_origins"] == 720


def test_maximum_example_budget_rejected(
    tmp_path,
):

    with pytest.raises(
        ValueError,
        match="maximum example budget",
    ):
        run_hollin_hill_experiment(
            source=tmp_path / "unused.csv",
            maximum_examples=1000,
            output_root=tmp_path,
        )


def test_invalid_example_budget(tmp_path):

    with pytest.raises(ValueError):
        run_hollin_hill_experiment(
            source=tmp_path / "unused.csv",
            maximum_examples=0,
            output_root=tmp_path,
        )


def test_json_report_written(tmp_path):

    path = tmp_path / "report.json"

    write_report(
        path,
        {
            "production_approval": False,
            "examples": 10,
        },
    )

    result = json.loads(path.read_text(encoding="utf-8"))

    assert result["examples"] == 10

    assert result["production_approval"] is False


def test_non_finite_report_rejected(tmp_path):

    with pytest.raises(ValueError):
        write_report(
            tmp_path / "invalid.json",
            {"value": float("nan")},
        )


@pytest.fixture(scope="module")
def experiment_result():

    dataset = make_research_dataset(
        number_of_origins=240,
    )

    return evaluate_research_dataset(
        dataset,
        SensorRegistry(),
    )


def test_research_training_connected(
    experiment_result,
):

    assert experiment_result["training_summary"]["trained_models"] == 3


def test_independent_evaluation_connected(
    experiment_result,
):

    assert experiment_result["independent_evaluation"]["evaluated_models"] == 1


def test_experiment_identity_connected(
    experiment_result,
):

    fingerprint = experiment_result["experiment_identity"]["split_sha256"]

    assert len(fingerprint) == 64


def test_horizon_report_connected(
    experiment_result,
):

    report = experiment_result["horizon_report"]

    assert report["total_sensor_groups"] == 1


def test_timing_information(
    experiment_result,
):

    for seconds in experiment_result["timing_seconds"].values():
        assert seconds >= 0


def test_production_approval_disabled(
    experiment_result,
):

    assert experiment_result["production_approval"] is False
