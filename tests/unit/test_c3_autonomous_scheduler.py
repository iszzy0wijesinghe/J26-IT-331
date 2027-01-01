"""Unit tests for the GeoNex C3 autonomous scheduler."""

import json
import time

import pytest
from pydantic import ValidationError

from components.c3_forecasting import (
    autonomous_scheduler as scheduler,
)
from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
    verify_checksum,
)


@pytest.fixture
def config():
    return scheduler.AutonomousSchedulerConfig(
        policy_version="1.0.0",
        dataset_refresh_interval_seconds=21600,
        learning_interval_seconds=900,
        forecast_interval_seconds=300,
        stage_timeout_seconds=7200,
    )


@pytest.fixture
def profile(tmp_path):
    return {
        "source_origin": "PHYSICAL_DEMO",
        "storage_paths": {
            "live_snapshots": str(
                tmp_path / "snapshots"
            ),
        },
    }


@pytest.fixture
def profile_path(
    tmp_path,
    profile,
):
    path = tmp_path / "profile.json"

    path.write_text(
        json.dumps(profile),
        encoding="utf-8",
    )

    return path


@pytest.fixture
def state():
    return scheduler.SchedulerState()


@pytest.fixture
def fake_executor(
    monkeypatch,
    tmp_path,
):
    calls = []

    failures = set()

    def fake_run_stage(
        *,
        stage,
        profile,
        profile_path,
        config,
        options,
        tick_directory,
        learning_report_path=None,
    ):
        calls.append(
            {
                "stage": stage,
                "learning_report_path": (
                    learning_report_path
                ),
                "options": options,
            }
        )

        failed = stage in failures

        return {
            "stage": stage,
            "status": (
                "FAILED"
                if failed
                else "COMPLETED"
            ),
            "module_status": (
                "FAILED"
                if failed
                else "COMPLETED_EXAMPLE"
            ),
            "report_path": str(
                tmp_path
                / f"{stage.lower()}.json"
            ),
            "report_sha256": "a" * 64,
            "error": (
                "Example stage failure"
                if failed
                else None
            ),
        }

    monkeypatch.setattr(
        scheduler,
        "run_stage",
        fake_run_stage,
    )

    return calls, failures


def execute_tick(
    *,
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    options=None,
):
    if options is None:
        options = (
            scheduler.ExecutionOptions()
        )

    return scheduler.run_scheduler_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        options=options,
        state=state,
        run_root=tmp_path / "runs",
    )


def test_default_configuration():
    config = (
        scheduler.load_autonomous_scheduler_config()
    )

    assert (
        config.dataset_refresh_interval_seconds
        == 21600
    )

    assert (
        config.learning_interval_seconds
        == 900
    )

    assert (
        config.forecast_interval_seconds
        == 300
    )


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        True,
        1.5,
        "300",
    ],
)
def test_invalid_forecast_interval(
    config,
    value,
):
    values = config.model_dump()

    values[
        "forecast_interval_seconds"
    ] = value

    with pytest.raises(
        ValidationError
    ):
        scheduler.AutonomousSchedulerConfig.model_validate(
            values
        )


def test_unknown_configuration_field(
    config,
):
    values = config.model_dump()

    values[
        "unexpected_parameter"
    ] = True

    with pytest.raises(
        ValidationError
    ):
        scheduler.AutonomousSchedulerConfig.model_validate(
            values
        )


def test_default_execution_options():
    options = scheduler.ExecutionOptions()

    options.validate()

    assert not options.execute_development

    assert not options.apply_development

    assert not options.trust_local_models

    assert not options.record_development_forecasts


def test_training_requires_holdout_review():
    options = scheduler.ExecutionOptions(
        execute_development=True,
    )

    with pytest.raises(
        ValueError,
        match="holdout",
    ):
        options.validate()


def test_holdout_review_requires_training():
    options = scheduler.ExecutionOptions(
        confirm_holdout_history_reviewed=True,
    )

    with pytest.raises(
        ValueError
    ):
        options.validate()


def test_application_requires_training():
    options = scheduler.ExecutionOptions(
        apply_development=True,
    )

    with pytest.raises(
        ValueError
    ):
        options.validate()


def test_recording_requires_local_model_trust():
    options = scheduler.ExecutionOptions(
        record_development_forecasts=True,
    )

    with pytest.raises(
        ValueError
    ):
        options.validate()


def test_valid_development_execution():
    options = scheduler.ExecutionOptions(
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=True,
        trust_local_models=True,
        record_development_forecasts=True,
    )

    options.validate()


def test_adaptation_requires_learning_report(
    tmp_path,
):
    with pytest.raises(
        ValueError
    ):
        scheduler.build_stage_command(
            stage=scheduler.ADAPTATION,
            profile_path=(
                tmp_path / "profile.json"
            ),
            stage_root=tmp_path,
            options=(
                scheduler.ExecutionOptions()
            ),
        )


def test_adaptation_arguments_forwarded(
    tmp_path,
):
    options = scheduler.ExecutionOptions(
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=True,
    )

    learning_path = (
        tmp_path / "learning_report.json"
    )

    command = scheduler.build_stage_command(
        stage=scheduler.ADAPTATION,
        profile_path=(
            tmp_path / "profile.json"
        ),
        stage_root=tmp_path,
        options=options,
        learning_report_path=learning_path,
    )

    assert "--execute-development" in command

    assert (
        "--confirm-holdout-history-reviewed"
        in command
    )

    assert "--apply-development" in command

    assert str(learning_path) in command


def test_forecasting_arguments_forwarded(
    tmp_path,
):
    options = scheduler.ExecutionOptions(
        trust_local_models=True,
        record_development_forecasts=True,
    )

    command = scheduler.build_stage_command(
        stage=scheduler.FORECASTING,
        profile_path=(
            tmp_path / "profile.json"
        ),
        stage_root=tmp_path,
        options=options,
    )

    assert "--trust-local-models" in command

    assert (
        "--record-development-forecasts"
        in command
    )


def test_planning_does_not_authorize_training(
    tmp_path,
):
    command = scheduler.build_stage_command(
        stage=scheduler.ADAPTATION,
        profile_path=(
            tmp_path / "profile.json"
        ),
        stage_root=tmp_path,
        options=(
            scheduler.ExecutionOptions()
        ),
        learning_report_path=(
            tmp_path / "learning_report.json"
        ),
    )

    assert (
        "--execute-development"
        not in command
    )

    assert "--apply-development" not in command


def test_parse_pipeline_summary():
    output = (
        '{"run_id": "test_run", '
        '"status": "COMPLETED"}\n'
        "Report: example.json"
    )

    summary = (
        scheduler.parse_pipeline_summary(
            output
        )
    )

    assert summary["run_id"] == "test_run"

    assert summary["status"] == "COMPLETED"


@pytest.mark.parametrize(
    "run_id",
    [
        "../outside",
        "../../outside",
        "a/b",
        "",
        None,
    ],
)
def test_invalid_pipeline_run_identifier(
    run_id,
):
    output = json.dumps(
        {
            "run_id": run_id,
        }
    )

    with pytest.raises(
        ValueError
    ):
        scheduler.parse_pipeline_summary(
            output
        )


def test_empty_dataset_refresh_is_successful():
    assert scheduler.stage_completed_successfully(
        scheduler.DATASET_REFRESH,
        {
            "status": (
                "COMPLETED_NO_ELIGIBLE_TRAINING_GROUPS"
            ),
            "error": None,
        },
    )


def test_empty_learning_is_successful():
    assert scheduler.stage_completed_successfully(
        scheduler.LEARNING,
        {
            "status": (
                "COMPLETED_NO_LEARNING_EVIDENCE"
            ),
            "error": None,
        },
    )


def test_empty_forecasting_is_successful():
    assert scheduler.stage_completed_successfully(
        scheduler.FORECASTING,
        {
            "status": (
                "COMPLETED_NO_ACTIVE_FORECASTS"
            ),
            "eligible_for_latest_publication": True,
            "error": None,
        },
    )


def test_blocked_forecasting_is_not_successful():
    assert not scheduler.stage_completed_successfully(
        scheduler.FORECASTING,
        {
            "status": (
                "COMPLETED_INFERENCE_BLOCKED"
            ),
            "eligible_for_latest_publication": False,
            "error": None,
        },
    )


def test_stage_error_not_ignored():
    assert not scheduler.stage_completed_successfully(
        scheduler.LEARNING,
        {
            "status": (
                "COMPLETED_NO_LEARNING_EVIDENCE"
            ),
            "error": "Unexpected failure",
        },
    )


def test_initial_stage_execution_order(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, _ = fake_executor

    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    assert [
        call["stage"]
        for call in calls
    ] == [
        scheduler.DATASET_REFRESH,
        scheduler.LEARNING,
        scheduler.ADAPTATION,
        scheduler.FORECASTING,
    ]

    assert report["status"] == "COMPLETED"

    assert report["completed_stage_count"] == 4


def test_learning_report_forwarded(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, _ = fake_executor

    execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    adaptation_call = calls[2]

    assert (
        adaptation_call["stage"]
        == scheduler.ADAPTATION
    )

    assert (
        adaptation_call["learning_report_path"]
        == tmp_path / "learning.json"
    )


def test_refresh_failure_blocks_adaptation(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, failures = fake_executor

    failures.add(
        scheduler.DATASET_REFRESH
    )

    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    executed_stages = [
        call["stage"]
        for call in calls
    ]

    assert (
        scheduler.ADAPTATION
        not in executed_stages
    )

    assert (
        scheduler.FORECASTING
        in executed_stages
    )

    assert report["failed_stage_count"] == 1

    assert report["skipped_stage_count"] == 1

    assert not state.refresh_ready


def test_learning_failure_blocks_adaptation(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, failures = fake_executor

    failures.add(
        scheduler.LEARNING
    )

    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    assert scheduler.ADAPTATION not in [
        call["stage"]
        for call in calls
    ]

    assert report["status"] == (
        "COMPLETED_WITH_STAGE_ISSUES"
    )


def test_development_adaptation_failure_stops_scheduler(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, failures = fake_executor

    failures.add(
        scheduler.ADAPTATION
    )

    options = scheduler.ExecutionOptions(
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=True,
    )

    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
        options=options,
    )

    assert report["stop_required"]

    assert report["status"] == "STOP_REQUIRED"

    assert scheduler.FORECASTING not in [
        call["stage"]
        for call in calls
    ]


def test_forecasting_only_tick(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, _ = fake_executor

    current = time.monotonic()

    state.next_refresh = current + 3600

    state.next_learning = current + 900

    state.next_forecast = current - 1

    state.refresh_ready = True

    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    assert [
        call["stage"]
        for call in calls
    ] == [
        scheduler.FORECASTING,
    ]

    assert report["completed_stage_count"] == 1


def test_no_stages_due(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    calls, _ = fake_executor

    current = time.monotonic()

    state.next_refresh = current + 3600

    state.next_learning = current + 900

    state.next_forecast = current + 300

    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    assert not calls

    assert report["status"] == "NO_STAGES_DUE"


def test_schedule_deadlines_updated(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    current = time.monotonic()

    assert state.next_refresh > current

    assert state.next_learning > current

    assert state.next_forecast > current

    assert state.refresh_ready


def test_scheduler_report_integrity(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    verify_checksum(
        report,
        "scheduler_report_sha256",
    )


def test_scheduler_report_persisted(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    path = (
        tmp_path
        / "runs"
        / report["run_id"]
        / "scheduler_report.json"
    )

    assert path.is_file()

    saved = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    assert saved == report


def test_scheduler_report_cannot_be_overwritten(
    tmp_path,
):
    path = tmp_path / "report.json"

    scheduler.persist_scheduler_report(
        path,
        {
            "status": "ORIGINAL",
        },
    )

    with pytest.raises(
        FileExistsError
    ):
        scheduler.persist_scheduler_report(
            path,
            {
                "status": "REPLACEMENT",
            },
        )


def test_scheduler_lock_prevents_overlap(
    tmp_path,
):
    root = tmp_path / "scheduler"

    with scheduler.scheduler_execution_lock(
        root
    ):
        with pytest.raises(
            RuntimeError,
            match="scheduler lock",
        ):
            with scheduler.scheduler_execution_lock(
                root
            ):
                pytest.fail(
                    "Overlapping lock acquired."
                )


def test_scheduler_lock_released(
    tmp_path,
):
    root = tmp_path / "scheduler"

    with pytest.raises(
        RuntimeError,
        match="example",
    ):
        with scheduler.scheduler_execution_lock(
            root
        ):
            raise RuntimeError(
                "example"
            )

    with scheduler.scheduler_execution_lock(
        root
    ):
        pass


def test_verified_stage_report(
    tmp_path,
):
    specification = (
        scheduler.STAGE_SPECIFICATIONS[
            scheduler.LEARNING
        ]
    )

    run_directory = (
        tmp_path / "learning_run"
    )

    run_directory.mkdir()

    report = {
        "run_id": "learning_run",
        "source_origin": "PHYSICAL_DEMO",
        "status": (
            "COMPLETED_NO_LEARNING_EVIDENCE"
        ),
        "error": None,
        "production_approval": False,
    }

    report[
        specification.checksum_field
    ] = canonical_sha256(
        report
    )

    path = (
        run_directory
        / specification.filename
    )

    path.write_text(
        json.dumps(report),
        encoding="utf-8",
    )

    verified_path, verified_report = (
        scheduler.verify_stage_report(
            stage=scheduler.LEARNING,
            stage_root=tmp_path,
            summary=report,
            source_origin="PHYSICAL_DEMO",
        )
    )

    assert verified_path == path.resolve()

    assert verified_report == report


def test_stage_report_source_mismatch(
    tmp_path,
):
    specification = (
        scheduler.STAGE_SPECIFICATIONS[
            scheduler.LEARNING
        ]
    )

    directory = (
        tmp_path / "learning_run"
    )

    directory.mkdir()

    report = {
        "run_id": "learning_run",
        "source_origin": "OTHER_SOURCE",
        "status": (
            "COMPLETED_NO_LEARNING_EVIDENCE"
        ),
        "error": None,
        "production_approval": False,
    }

    report[
        specification.checksum_field
    ] = canonical_sha256(
        report
    )

    path = (
        directory
        / specification.filename
    )

    path.write_text(
        json.dumps(report),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="source origin",
    ):
        scheduler.verify_stage_report(
            stage=scheduler.LEARNING,
            stage_root=tmp_path,
            summary=report,
            source_origin="PHYSICAL_DEMO",
        )


def test_no_production_approval(
    profile,
    profile_path,
    config,
    state,
    tmp_path,
    fake_executor,
):
    report = execute_tick(
        profile=profile,
        profile_path=profile_path,
        config=config,
        state=state,
        tmp_path=tmp_path,
    )

    assert (
        report["production_approval"]
        is False
    )

    assert (
        report["automatic_warning_authorized"]
        is False
    )