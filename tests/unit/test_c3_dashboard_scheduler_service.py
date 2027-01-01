"""Tests for the GeoNex C3 dashboard scheduler monitor."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.api.dashboard_scheduler_service import (
    build_scheduler_overview,
    find_latest_scheduler_directory,
    serialize_scheduler_stage,
    validate_duration,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
)
from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
)


@pytest.fixture
def as_of():

    return datetime(
        2027,
        1,
        1,
        3,
        0,
        tzinfo=UTC,
    )


def save_report(
    path,
    report,
):

    payload = {key: value for key, value in report.items() if key != "scheduler_report_sha256"}

    payload["scheduler_report_sha256"] = canonical_sha256(payload)

    path.write_text(
        json.dumps(
            payload,
            indent=4,
        ),
        encoding="utf-8",
    )

    return payload


@pytest.fixture
def publication(
    tmp_path,
    as_of,
):

    root = tmp_path / "autonomous_scheduler_runs"

    run_id = "c3_scheduler_physical_demo_20270101_025800_000000_aabbccdd"

    directory = root / run_id

    directory.mkdir(parents=True)

    started_at = as_of - timedelta(seconds=120)

    completed_at = started_at + timedelta(seconds=15)

    path = directory / "scheduler_report.json"

    report = save_report(
        path,
        {
            "scheduler_version": ("autonomous-scheduler-1.0.0"),
            "run_id": run_id,
            "source_origin": "PHYSICAL_DEMO",
            "status": "COMPLETED",
            "execution_mode": "PLANNING",
            "started_at": (started_at.isoformat()),
            "completed_at": (completed_at.isoformat()),
            "duration_seconds": 15.0,
            "completed_stage_count": 1,
            "failed_stage_count": 0,
            "skipped_stage_count": 0,
            "dataset_refresh_ready": True,
            "stop_required": False,
            "error": None,
            "production_approval": False,
            "automatic_warning_authorized": False,
            "stages": [
                {
                    "stage": "FORECASTING",
                    "status": "COMPLETED",
                    "module_status": ("COMPLETED_NO_ACTIVE_FORECASTS"),
                    "duration_seconds": 15.0,
                    "error": None,
                    "report_path": ("private/report.json"),
                    "log_path": ("private/forecasting.log"),
                },
            ],
        },
    )

    return {
        "root": tmp_path,
        "scheduler_root": root,
        "directory": directory,
        "report_path": path,
        "report": report,
    }


def read_overview(
    publication,
    as_of,
):

    return build_scheduler_overview(
        live_snapshot_root=publication["root"],
        source_origin="PHYSICAL_DEMO",
        as_of=as_of,
    )


def test_missing_scheduler_reports(
    tmp_path,
    as_of,
):

    result = build_scheduler_overview(
        live_snapshot_root=tmp_path,
        source_origin="PHYSICAL_DEMO",
        as_of=as_of,
    )

    assert result["status"] == ("NO_SCHEDULER_REPORTS")

    assert not result["publication_verified"]


def test_verified_scheduler_report(
    publication,
    as_of,
):

    result = read_overview(
        publication,
        as_of,
    )

    assert result["status"] == ("COMPLETED")

    assert result["publication_verified"]

    assert result["completed_stage_count"] == 1


def test_scheduler_report_age(
    publication,
    as_of,
):

    result = read_overview(
        publication,
        as_of,
    )

    assert result["report_age_seconds"] == 105


def test_forecasting_stage_preserved(
    publication,
    as_of,
):

    result = read_overview(
        publication,
        as_of,
    )

    stage = result["stages"][0]

    assert stage["stage"] == "FORECASTING"

    assert stage["module_status"] == ("COMPLETED_NO_ACTIVE_FORECASTS")


def test_no_private_paths_exposed(
    publication,
    as_of,
):

    result = read_overview(
        publication,
        as_of,
    )

    assert "report_path" not in result["stages"][0]

    assert "log_path" not in result["stages"][0]


def test_no_process_liveness_claim(
    publication,
    as_of,
):

    result = read_overview(
        publication,
        as_of,
    )

    assert result["scheduler_running"] is None


def test_latest_scheduler_directory(
    publication,
):

    directory = publication["scheduler_root"] / (
        "c3_scheduler_physical_demo_20270101_025900_000000_11223344"
    )

    directory.mkdir()

    latest = find_latest_scheduler_directory(
        scheduler_root=publication["scheduler_root"],
        source_origin="PHYSICAL_DEMO",
    )

    assert latest == directory


def test_other_source_ignored(
    publication,
):

    directory = publication["scheduler_root"] / (
        "c3_scheduler_other_source_20270101_030000_000000_11223344"
    )

    directory.mkdir()

    latest = find_latest_scheduler_directory(
        scheduler_root=publication["scheduler_root"],
        source_origin="PHYSICAL_DEMO",
    )

    assert latest == publication["directory"]


def test_latest_tick_not_published(
    publication,
    as_of,
):

    directory = publication["scheduler_root"] / (
        "c3_scheduler_physical_demo_20270101_025900_000000_11223344"
    )

    directory.mkdir()

    result = read_overview(
        publication,
        as_of,
    )

    assert result["status"] == ("LATEST_TICK_NOT_PUBLISHED")

    assert not result["publication_verified"]


def test_tampered_scheduler_report(
    publication,
    as_of,
):

    report = {
        **publication["report"],
        "completed_stage_count": 999,
    }

    publication["report_path"].write_text(
        json.dumps(report),
        encoding="utf-8",
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            as_of,
        )


def test_stage_count_mismatch(
    publication,
    as_of,
):

    save_report(
        publication["report_path"],
        {
            **publication["report"],
            "completed_stage_count": 999,
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            as_of,
        )


def test_source_mismatch(
    publication,
    as_of,
):

    save_report(
        publication["report_path"],
        {
            **publication["report"],
            "source_origin": "OTHER_SOURCE",
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            as_of,
        )


def test_future_report_rejected(
    publication,
    as_of,
):

    save_report(
        publication["report_path"],
        {
            **publication["report"],
            "completed_at": (as_of + timedelta(hours=1)).isoformat(),
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            as_of,
        )


@pytest.mark.parametrize(
    "value",
    [
        -1,
        True,
        float("nan"),
        float("inf"),
        "15",
    ],
)
def test_invalid_duration(
    value,
):

    with pytest.raises(ValueError):
        validate_duration(value)


def test_failed_stage_serialization():

    result = serialize_scheduler_stage(
        {
            "stage": "LEARNING",
            "status": "FAILED",
            "module_status": None,
            "duration_seconds": 1.5,
            "error": ("Private internal exception."),
        }
    )

    assert result["error_present"]

    assert "error" not in result


def test_skipped_stage_serialization():

    result = serialize_scheduler_stage(
        {
            "stage": "ADAPTATION",
            "status": "SKIPPED",
            "module_status": None,
        }
    )

    assert result["duration_seconds"] is None

    assert not result["error_present"]


def test_no_production_approval(
    publication,
    as_of,
):

    result = read_overview(
        publication,
        as_of,
    )

    assert result["production_approval"] is False

    assert result["automatic_warning_authorized"] is False
