"""Tests for the automated C3 historical forecasting lifecycle."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting import (
    research_forecast_lifecycle as lifecycle,
)
from components.c3_forecasting.research_performance_monitor import (
    PerformancePolicy,
)

START = datetime(
    2021,
    12,
    15,
    tzinfo=UTC,
)

END = START + timedelta(hours=6)


def capability(
    sensor_id,
    zone_id="ZONE-A",
    horizons=(1800, 3600, 10800),
):
    return SimpleNamespace(
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        family="soil_moisture",
        canonical_unit="fraction",
        qualified_research_horizons_seconds=list(horizons),
    )


@pytest.fixture
def report():
    return SimpleNamespace(
        split_sha256="a" * 64,
        sensors=[
            capability("SM-A1"),
            capability("SM-A2"),
        ],
    )


@pytest.fixture
def policy():
    return PerformancePolicy(
        policy_version="test-lifecycle-v1",
        minimum_examples=3,
        minimum_unique_targets=3,
        minimum_unique_origins=3,
        minimum_coverage=0.90,
        maximum_mae=0.02,
        maximum_outside_tolerance_rate=0.10,
    )


@pytest.fixture
def fake_services(
    monkeypatch,
):
    calls = {
        "forecast": [],
        "reconciliation": [],
        "monitor": [],
    }

    def execute(**kwargs):
        calls["forecast"].append(kwargs)

        return {
            "total_forecasts": 3,
            "available_forecasts": 3,
            "unavailable_forecasts": 0,
            "forecasts": [],
        }

    def reconcile(**kwargs):
        calls["reconciliation"].append(kwargs)

        return {
            "total_forecasts": 3,
            "reconciled_forecasts": 3,
            "pending_forecasts": 0,
            "other_unresolved_forecasts": 0,
        }

    def monitor(**kwargs):
        calls["monitor"].append(kwargs)

        return {
            "total_monitoring_groups": 6,
            "insufficient_evidence_groups": 0,
            "within_research_policy_groups": 6,
            "review_required_groups": 0,
            "production_approval": False,
        }

    monkeypatch.setattr(
        lifecycle,
        "execute_research_forecasts",
        execute,
    )

    monkeypatch.setattr(
        lifecycle,
        "reconcile_forecast_timeline",
        reconcile,
    )

    monkeypatch.setattr(
        lifecycle,
        "build_performance_report",
        monitor,
    )

    return calls


@pytest.fixture
def arguments(
    report,
    policy,
    fake_services,
    tmp_path,
):
    return {
        "report": report,
        "replay": object(),
        "feature_engineer": object(),
        "baseline": object(),
        "registry": object(),
        "start_time": START,
        "end_time": END,
        "evaluation_label_cutoff": (START - timedelta(days=1)),
        "as_of": (START + timedelta(days=2)),
        "origin_stride_seconds": 7200,
        "tolerances": {
            (
                "soil_moisture",
                "fraction",
            ): 0.005,
        },
        "policies": {
            (
                "soil_moisture",
                "fraction",
            ): policy,
        },
        "output_directory": (tmp_path / "lifecycle"),
        "maximum_jobs": 100,
        "maximum_forecasts": 100,
    }


def test_origin_generation():
    origins = list(
        lifecycle.generate_lifecycle_origins(
            start_time=START,
            end_time=END,
            origin_stride_seconds=7200,
        )
    )

    assert origins == [
        START,
        START + timedelta(hours=2),
        START + timedelta(hours=4),
    ]


def test_end_is_exclusive():
    origins = list(
        lifecycle.generate_lifecycle_origins(
            start_time=START,
            end_time=END,
            origin_stride_seconds=3600,
        )
    )

    assert END not in origins

    assert len(origins) == 6


def test_workload_estimation(report):
    result = lifecycle.estimate_lifecycle_workload(
        report=report,
        start_time=START,
        end_time=END,
        origin_stride_seconds=7200,
    )

    assert result["forecast_origins"] == 3

    assert result["sensor_count"] == 2

    assert result["forecast_jobs"] == 6

    assert result["potential_forecasts"] == 18


def test_unequal_sensor_capabilities(report):
    report.sensors[1].qualified_research_horizons_seconds = [1800]

    result = lifecycle.estimate_lifecycle_workload(
        report=report,
        start_time=START,
        end_time=END,
        origin_stride_seconds=7200,
    )

    assert result["potential_forecasts"] == 12


def test_sensor_selection(report):
    selected = lifecycle.selected_sensor_capabilities(
        report,
        sensor_ids=["SM-A1"],
    )

    assert len(selected) == 1

    assert selected[0].sensor_instance_id == ("SM-A1")


def test_zone_selection(report):
    report.sensors.append(
        capability(
            "SM-B1",
            zone_id="ZONE-B",
        )
    )

    selected = lifecycle.selected_sensor_capabilities(
        report,
        zone_ids=["ZONE-B"],
    )

    assert len(selected) == 1

    assert selected[0].zone_id == ("ZONE-B")


def test_unknown_sensor_rejected(report):
    with pytest.raises(
        ValueError,
        match="No research sensors selected",
    ):
        lifecycle.selected_sensor_capabilities(
            report,
            sensor_ids=[
                "UNKNOWN-SENSOR",
            ],
        )


def test_duplicate_sensor_capability(report):
    report.sensors.append(capability("SM-A1"))

    with pytest.raises(
        ValueError,
        match="Ambiguous sensor capability",
    ):
        lifecycle.selected_sensor_capabilities(report)


def test_successful_lifecycle(arguments):
    result = lifecycle.run_research_lifecycle(**arguments)

    assert result["status"] == "COMPLETED"

    assert result["completed_jobs"] == 6

    assert result["total_forecasts"] == 18

    assert result["reconciled_forecasts"] == 18


def test_forecasting_called_for_every_job(
    arguments,
    fake_services,
):
    lifecycle.run_research_lifecycle(**arguments)

    assert len(fake_services["forecast"]) == 6

    assert len(fake_services["reconciliation"]) == 6


def test_monitor_called_once(
    arguments,
    fake_services,
):
    lifecycle.run_research_lifecycle(**arguments)

    assert len(fake_services["monitor"]) == 1

    assert len(fake_services["monitor"][0]["reports"]) == 6


def test_forecast_timelines_saved(
    arguments,
):
    lifecycle.run_research_lifecycle(**arguments)

    path = arguments["output_directory"] / "forecast_timelines.jsonl"

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    assert len(records) == 6


def test_reconciliation_reports_saved(
    arguments,
):
    lifecycle.run_research_lifecycle(**arguments)

    path = arguments["output_directory"] / "reconciliation_reports.jsonl"

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    assert len(records) == 6


def test_performance_report_saved(
    arguments,
):
    lifecycle.run_research_lifecycle(**arguments)

    path = arguments["output_directory"] / "performance_report.json"

    result = json.loads(path.read_text(encoding="utf-8"))

    assert result["total_monitoring_groups"] == 6


def test_lifecycle_manifest_saved(
    arguments,
):
    lifecycle.run_research_lifecycle(**arguments)

    path = arguments["output_directory"] / "lifecycle_manifest.json"

    result = json.loads(path.read_text(encoding="utf-8"))

    assert result["status"] == ("COMPLETED")


def test_maximum_job_budget(
    arguments,
):
    arguments["maximum_jobs"] = 1

    with pytest.raises(
        ValueError,
        match="maximum job budget",
    ):
        lifecycle.run_research_lifecycle(**arguments)


def test_maximum_forecast_budget(
    arguments,
):
    arguments["maximum_forecasts"] = 1

    with pytest.raises(
        ValueError,
        match="maximum forecast budget",
    ):
        lifecycle.run_research_lifecycle(**arguments)


def test_qualification_cutoff(
    arguments,
):
    arguments["evaluation_label_cutoff"] = START + timedelta(days=1)

    with pytest.raises(
        ValueError,
        match="before qualification label cutoff",
    ):
        lifecycle.run_research_lifecycle(**arguments)


def test_invalid_reconciliation_cutoff(
    arguments,
):
    arguments["as_of"] = START

    with pytest.raises(
        ValueError,
        match="precedes final forecast origin",
    ):
        lifecycle.run_research_lifecycle(**arguments)


def test_invalid_time_window(report):
    with pytest.raises(
        ValueError,
        match="start must precede end",
    ):
        lifecycle.estimate_lifecycle_workload(
            report=report,
            start_time=END,
            end_time=START,
            origin_stride_seconds=7200,
        )


@pytest.mark.parametrize(
    "invalid_stride",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_origin_stride(
    report,
    invalid_stride,
):
    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        lifecycle.estimate_lifecycle_workload(
            report=report,
            start_time=START,
            end_time=END,
            origin_stride_seconds=invalid_stride,
        )


def test_missing_tolerance(arguments):
    arguments["tolerances"] = {}

    with pytest.raises(
        ValueError,
        match="Missing reconciliation tolerance",
    ):
        lifecycle.run_research_lifecycle(**arguments)


def test_missing_performance_policy(
    arguments,
):
    arguments["policies"] = {}

    with pytest.raises(
        ValueError,
        match="Missing performance monitoring policy",
    ):
        lifecycle.run_research_lifecycle(**arguments)


def test_failure_manifest_preserved(
    arguments,
    monkeypatch,
):
    def fail(**kwargs):
        raise RuntimeError("Simulated execution failure")

    monkeypatch.setattr(
        lifecycle,
        "execute_research_forecasts",
        fail,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated execution failure",
    ):
        lifecycle.run_research_lifecycle(**arguments)

    manifest_path = arguments["output_directory"] / "lifecycle_manifest.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["status"] == "FAILED"

    assert manifest["error_type"] == ("RuntimeError")


def test_existing_output_directory_rejected(
    arguments,
):
    arguments["output_directory"].mkdir()

    with pytest.raises(FileExistsError):
        lifecycle.run_research_lifecycle(**arguments)


def test_no_model_training_executed(
    arguments,
):
    result = lifecycle.run_research_lifecycle(**arguments)

    assert result["model_training_executed"] is False

    assert result["automatic_retraining_authorized"] is False


def test_no_production_approval(
    arguments,
):
    result = lifecycle.run_research_lifecycle(**arguments)

    assert result["production_approval"] is False
