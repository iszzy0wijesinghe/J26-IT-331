"""Continuous development forecasting and learning orchestration for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
    load_json,
    verify_checksum,
)

SCHEDULER_VERSION = "autonomous-scheduler-1.0.0"

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_CONFIG_PATH = Path(__file__).with_name(
    "autonomous_scheduler_config.json"
)

DEFAULT_PROFILE_PATH = Path(__file__).with_name(
    "integration_profile.json"
)

DATASET_REFRESH = "DATASET_REFRESH"
LEARNING = "LEARNING"
ADAPTATION = "ADAPTATION"
FORECASTING = "FORECASTING"


class AutonomousSchedulerConfig(BaseModel):
    """Configurable scheduler execution intervals."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    policy_version: str = Field(min_length=1)

    dataset_refresh_interval_seconds: int = Field(
        gt=0,
    )

    learning_interval_seconds: int = Field(
        gt=0,
    )

    forecast_interval_seconds: int = Field(
        gt=0,
    )

    stage_timeout_seconds: int = Field(
        gt=0,
    )


@dataclass(frozen=True)
class ExecutionOptions:
    """Explicit development execution permissions."""

    execute_development: bool = False

    confirm_holdout_history_reviewed: bool = False

    apply_development: bool = False

    trust_local_models: bool = False

    record_development_forecasts: bool = False

    def validate(self) -> None:
        """Reject inconsistent execution permissions."""

        if (
            self.execute_development
            and not self.confirm_holdout_history_reviewed
        ):
            raise ValueError(
                "Development training requires an explicit "
                "holdout history review acknowledgement."
            )

        if (
            self.confirm_holdout_history_reviewed
            and not self.execute_development
        ):
            raise ValueError(
                "Holdout history acknowledgement requires "
                "development execution."
            )

        if (
            self.apply_development
            and not self.execute_development
        ):
            raise ValueError(
                "Model lifecycle application requires "
                "development execution."
            )

        if (
            self.record_development_forecasts
            and not self.trust_local_models
        ):
            raise ValueError(
                "Forecast recording requires explicit trust "
                "in locally stored model artifacts."
            )


@dataclass
class SchedulerState:
    """In-memory scheduling state for one scheduler session."""

    next_refresh: float = 0.0

    next_learning: float = 0.0

    next_forecast: float = 0.0

    refresh_ready: bool = False

    def next_due(self) -> float:
        """Return the next scheduled execution time."""

        return min(
            self.next_refresh,
            self.next_learning,
            self.next_forecast,
        )


@dataclass(frozen=True)
class StageSpecification:
    """Existing pipeline module and its persisted report contract."""

    module: str

    directory: str

    filename: str

    checksum_field: str


STAGE_SPECIFICATIONS = {
    DATASET_REFRESH: StageSpecification(
        module="autonomous_dataset_refresh",
        directory="autonomous_dataset_refresh_runs",
        filename="dataset_refresh_report.json",
        checksum_field="refresh_report_sha256",
    ),
    LEARNING: StageSpecification(
        module="autonomous_learning_pipeline",
        directory="autonomous_learning_runs",
        filename="learning_report.json",
        checksum_field="learning_report_sha256",
    ),
    ADAPTATION: StageSpecification(
        module="autonomous_adaptation_pipeline",
        directory="autonomous_adaptation_runs",
        filename="adaptation_report.json",
        checksum_field="adaptation_report_sha256",
    ),
    FORECASTING: StageSpecification(
        module="autonomous_forecasting_pipeline",
        directory="autonomous_runs",
        filename="cycle_report.json",
        checksum_field="cycle_report_sha256",
    ),
}


def load_autonomous_scheduler_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> AutonomousSchedulerConfig:
    """Load the scheduler configuration."""

    return AutonomousSchedulerConfig.model_validate(
        load_json(Path(path)),
    )


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""

    return datetime.now(UTC)


def resolve_project_path(
    value: str | Path,
) -> Path:
    """Resolve a path relative to the project root."""

    path = Path(value)

    if not path.is_absolute():
        path = PROJECT_ROOT / path

    return path.resolve()


def load_scheduler_profile(
    path: str | Path,
) -> dict:
    """Load the scheduler integration profile."""

    profile = load_json(
        resolve_project_path(path),
    )

    source_origin = profile.get("source_origin")

    if not isinstance(source_origin, str):
        raise ValueError(
            "Integration profile source origin is unavailable."
        )

    if not re.fullmatch(
        r"[A-Za-z0-9_]+",
        source_origin,
    ):
        raise ValueError(
            "Invalid integration profile source origin."
        )

    storage_paths = profile.get("storage_paths")

    if not isinstance(storage_paths, dict):
        raise ValueError(
            "Integration profile storage paths are unavailable."
        )

    live_snapshots = storage_paths.get(
        "live_snapshots"
    )

    if (
        not isinstance(live_snapshots, str)
        or not live_snapshots.strip()
    ):
        raise ValueError(
            "Live snapshot storage path is unavailable."
        )

    return profile


@contextmanager
def scheduler_execution_lock(
    run_root: Path,
) -> Iterator[None]:
    """Prevent overlapping scheduler processes using the same root."""

    run_root.mkdir(
        parents=True,
        exist_ok=True,
    )

    lock_path = run_root / "scheduler_lock.sqlite3"

    connection = sqlite3.connect(
        lock_path,
        timeout=0,
    )

    try:
        try:
            connection.execute(
                "BEGIN IMMEDIATE"
            )

        except sqlite3.OperationalError as error:
            raise RuntimeError(
                "Unable to acquire the C3 scheduler lock. "
                "Another scheduler may already be running."
            ) from error

        yield

    finally:
        try:
            if connection.in_transaction:
                connection.rollback()

        finally:
            connection.close()


def generate_run_id(
    source_origin: str,
) -> str:
    """Generate a unique scheduler tick identifier."""

    timestamp = utc_now().strftime(
        "%Y%m%d_%H%M%S_%f"
    )

    suffix = uuid4().hex[:8]

    return (
        f"c3_scheduler_"
        f"{source_origin.lower()}_"
        f"{timestamp}_{suffix}"
    )


def build_stage_command(
    *,
    stage: str,
    profile_path: Path,
    stage_root: Path,
    options: ExecutionOptions,
    learning_report_path: Path | None = None,
) -> list[str]:
    """Construct a command for an existing autonomous pipeline."""

    options.validate()

    specification = STAGE_SPECIFICATIONS[stage]

    command = [
        sys.executable,
        "-u",
        "-m",
        (
            "components.c3_forecasting."
            f"{specification.module}"
        ),
        "--profile",
        str(profile_path),
        "--run-root",
        str(stage_root),
    ]

    if stage == ADAPTATION:
        if learning_report_path is None:
            raise ValueError(
                "Adaptation requires a verified learning report."
            )

        command.extend(
            [
                "--learning-report",
                str(learning_report_path),
            ]
        )

        if options.execute_development:
            command.append(
                "--execute-development"
            )

        if options.confirm_holdout_history_reviewed:
            command.append(
                "--confirm-holdout-history-reviewed"
            )

        if options.apply_development:
            command.append(
                "--apply-development"
            )

    if stage == FORECASTING:
        if options.trust_local_models:
            command.append(
                "--trust-local-models"
            )

        if options.record_development_forecasts:
            command.append(
                "--record-development-forecasts"
            )

    return command


def parse_pipeline_summary(
    output: str,
) -> dict:
    """Read the leading JSON summary from a pipeline CLI."""

    decoder = json.JSONDecoder()

    summary, _ = decoder.raw_decode(
        output.lstrip("\ufeff \r\n\t")
    )

    if not isinstance(summary, dict):
        raise ValueError(
            "Pipeline summary must be a JSON object."
        )

    run_id = summary.get("run_id")

    if not isinstance(run_id, str):
        raise ValueError(
            "Pipeline summary has no run identifier."
        )

    if not re.fullmatch(
        r"[A-Za-z0-9_-]+",
        run_id,
    ):
        raise ValueError(
            "Invalid pipeline run identifier."
        )

    return summary


def verify_stage_report(
    *,
    stage: str,
    stage_root: Path,
    summary: dict,
    source_origin: str,
) -> tuple[Path, dict]:
    """Verify the exact persisted report produced by a child pipeline."""

    specification = STAGE_SPECIFICATIONS[stage]

    run_id = summary["run_id"]

    if (
        not isinstance(run_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9_-]+",
            run_id,
        )
    ):
        raise ValueError(
            "Invalid pipeline run identifier."
        )

    stage_root = stage_root.resolve()

    report_path = (
        stage_root
        / run_id
        / specification.filename
    )

    if (
        report_path.parent.is_symlink()
        or report_path.is_symlink()
    ):
        raise ValueError(
            "Pipeline report symlink rejected."
        )

    report_path = report_path.resolve()

    if not report_path.is_relative_to(
        stage_root
    ):
        raise ValueError(
            "Pipeline report is outside its expected directory."
        )

    report = load_json(
        report_path,
    )

    verify_checksum(
        report,
        specification.checksum_field,
    )

    if report.get("run_id") != run_id:
        raise ValueError(
            "Pipeline run identity mismatch."
        )

    if report.get("source_origin") != source_origin:
        raise ValueError(
            "Pipeline source origin mismatch."
        )

    if (
        report[specification.checksum_field]
        != summary.get(
            specification.checksum_field
        )
    ):
        raise ValueError(
            "Pipeline summary checksum mismatch."
        )

    if report.get("status") != summary.get(
        "status"
    ):
        raise ValueError(
            "Pipeline summary status mismatch."
        )

    if report.get("production_approval") is not False:
        raise ValueError(
            "Unexpected production approval in pipeline report."
        )

    return report_path, report


def stage_completed_successfully(
    stage: str,
    report: dict,
) -> bool:
    """Recognize valid successful and empty-data pipeline outcomes."""

    if report.get("error") is not None:
        return False

    status = report.get("status")

    if stage == DATASET_REFRESH:
        return status in {
            "COMPLETED_NO_ELIGIBLE_TRAINING_GROUPS",
            "COMPLETED_ELIGIBLE_DATASETS_AVAILABLE",
        }

    if stage == LEARNING:
        return status in {
            "COMPLETED_NO_LEARNING_EVIDENCE",
            "COMPLETED_LEARNING_EVIDENCE_AVAILABLE",
        }

    if stage == ADAPTATION:
        return status in {
            "COMPLETED_ADAPTATION_REVIEW",
            "COMPLETED_DEVELOPMENT_ADAPTATION",
            "COMPLETED_NO_EXECUTABLE_DATASET_PAIRS",
            "COMPLETED_NO_DATASET_PAIRS",
        }

    if stage == FORECASTING:
        return (
            isinstance(status, str)
            and status.startswith("COMPLETED")
            and report.get(
                "eligible_for_latest_publication"
            ) is True
        )

    return False


def run_stage(
    *,
    stage: str,
    profile: dict,
    profile_path: Path,
    config: AutonomousSchedulerConfig,
    options: ExecutionOptions,
    tick_directory: Path,
    learning_report_path: Path | None = None,
) -> dict:
    """Execute and verify one autonomous child pipeline."""

    started_at = utc_now()

    started_monotonic = time.monotonic()

    specification = STAGE_SPECIFICATIONS[stage]

    live_root = resolve_project_path(
        profile["storage_paths"][
            "live_snapshots"
        ]
    )

    stage_root = (
        live_root
        / specification.directory
    )

    stage_root.mkdir(
        parents=True,
        exist_ok=True,
    )

    log_path = (
        tick_directory
        / f"{stage.lower()}.log"
    )

    result = {
        "stage": stage,
        "status": "FAILED",
        "module_status": None,
        "started_at": started_at.isoformat(),
        "report_path": None,
        "report_sha256": None,
        "log_path": str(log_path),
        "return_code": None,
        "error": None,
    }

    try:
        command = build_stage_command(
            stage=stage,
            profile_path=profile_path,
            stage_root=stage_root,
            options=options,
            learning_report_path=learning_report_path,
        )

        environment = os.environ.copy()

        environment["PYTHONIOENCODING"] = "utf-8"

        print(
            f"[C3] Starting {stage}",
            flush=True,
        )

        with log_path.open(
            "x",
            encoding="utf-8",
        ) as log_file:
            process = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=environment,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                timeout=config.stage_timeout_seconds,
                check=False,
            )

        result["return_code"] = (
            process.returncode
        )

        output = log_path.read_text(
            encoding="utf-8",
            errors="replace",
        )

        summary = parse_pipeline_summary(
            output
        )

        report_path, report = verify_stage_report(
            stage=stage,
            stage_root=stage_root,
            summary=summary,
            source_origin=profile["source_origin"],
        )

        result["module_status"] = report[
            "status"
        ]

        result["report_path"] = str(
            report_path
        )

        result["report_sha256"] = report[
            specification.checksum_field
        ]

        if process.returncode != 0:
            raise RuntimeError(
                f"{stage} exited with code "
                f"{process.returncode}: "
                f"{report.get('error')}"
            )

        if not stage_completed_successfully(
            stage,
            report,
        ):
            raise RuntimeError(
                f"{stage} was not successful: "
                f"{report.get('status')}"
            )

        result["status"] = "COMPLETED"

    except Exception as error:
        result["error"] = (
            f"{type(error).__name__}: {error}"
        )

    result["completed_at"] = (
        utc_now().isoformat()
    )

    result["duration_seconds"] = round(
        time.monotonic()
        - started_monotonic,
        6,
    )

    print(
        f"[C3] {stage}: "
        f"{result['status']} — "
        f"{result['module_status']}",
        flush=True,
    )

    if result["error"]:
        print(
            f"[C3] Error: {result['error']}",
            flush=True,
        )

    return result


def skipped_stage(
    stage: str,
    reason: str,
) -> dict:
    """Represent an intentionally skipped dependency."""

    return {
        "stage": stage,
        "status": "SKIPPED",
        "module_status": None,
        "reason": reason,
        "error": None,
        "report_path": None,
        "report_sha256": None,
    }


def persist_scheduler_report(
    path: Path,
    report: dict,
) -> None:
    """Write a new immutable scheduler report."""

    with path.open(
        "x",
        encoding="utf-8",
    ) as file:
        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        file.write("\n")


def run_scheduler_tick(
    *,
    profile: dict,
    profile_path: Path,
    config: AutonomousSchedulerConfig,
    options: ExecutionOptions,
    state: SchedulerState,
    run_root: Path,
) -> dict:
    """Execute all currently due scheduler stages sequentially."""

    options.validate()

    started_at = utc_now()

    started_monotonic = time.monotonic()

    source_origin = profile[
        "source_origin"
    ]

    run_id = generate_run_id(
        source_origin,
    )

    tick_directory = (
        run_root / run_id
    )

    tick_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    report = {
        "scheduler_version": SCHEDULER_VERSION,
        "run_id": run_id,
        "source_origin": source_origin,
        "started_at": started_at.isoformat(),
        "policy": config.model_dump(
            mode="json"
        ),
        "execution_mode": (
            "DEVELOPMENT_ADAPTATION"
            if options.apply_development
            else "DEVELOPMENT_TRAINING"
            if options.execute_development
            else "PLANNING"
        ),
        "development_execution_requested": (
            options.execute_development
        ),
        "holdout_history_review_acknowledged": (
            options.confirm_holdout_history_reviewed
        ),
        "lifecycle_application_requested": (
            options.apply_development
        ),
        "local_model_trust_requested": (
            options.trust_local_models
        ),
        "forecast_recording_requested": (
            options.record_development_forecasts
        ),
        "stages": [],
        "status": None,
        "completed_stage_count": 0,
        "failed_stage_count": 0,
        "skipped_stage_count": 0,
        "stop_required": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "error": None,
    }

    refresh_due = (
        started_monotonic
        >= state.next_refresh
    )

    learning_due = (
        started_monotonic
        >= state.next_learning
        or refresh_due
    )

    forecast_due = (
        started_monotonic
        >= state.next_forecast
    )

    def execute(
        stage: str,
        learning_report_path: Path | None = None,
    ) -> dict:
        result = run_stage(
            stage=stage,
            profile=profile,
            profile_path=profile_path,
            config=config,
            options=options,
            tick_directory=tick_directory,
            learning_report_path=learning_report_path,
        )

        report["stages"].append(
            result
        )

        return result

    try:
        # Stage 1: refresh historical training evidence.
        if refresh_due:
            refresh_result = execute(
                DATASET_REFRESH
            )

            state.refresh_ready = (
                refresh_result["status"]
                == "COMPLETED"
            )

            state.next_refresh = (
                time.monotonic()
                + config.dataset_refresh_interval_seconds
            )

        # Stage 2: reconcile original forecasts with actuals.
        if learning_due:
            learning_result = execute(
                LEARNING
            )

            state.next_learning = (
                time.monotonic()
                + config.learning_interval_seconds
            )

            # Stage 3: use the exact verified learning report.
            if (
                learning_result["status"]
                == "COMPLETED"
                and state.refresh_ready
            ):
                if not learning_result.get(
                    "report_path"
                ):
                    raise ValueError(
                        "Successful learning report path "
                        "is unavailable."
                    )

                adaptation_result = execute(
                    ADAPTATION,
                    Path(
                        learning_result[
                            "report_path"
                        ]
                    ),
                )

                if (
                    adaptation_result["status"]
                    == "FAILED"
                    and options.execute_development
                ):
                    # A failed execution may have written
                    # model artifacts or lifecycle state.
                    report["stop_required"] = True

                    report["error"] = (
                        "Development adaptation failed. "
                        "Review possible partial model changes "
                        "before restarting the scheduler."
                    )

            else:
                report["stages"].append(
                    skipped_stage(
                        ADAPTATION,
                        (
                            "LEARNING_FAILED"
                            if learning_result["status"]
                            != "COMPLETED"
                            else "NO_SUCCESSFUL_DATASET_REFRESH"
                        ),
                    )
                )

        # Stage 4: produce forecasts using committed models.
        if report["stop_required"]:
            if forecast_due:
                report["stages"].append(
                    skipped_stage(
                        FORECASTING,
                        "ADAPTATION_REVIEW_REQUIRED",
                    )
                )

        elif (
            forecast_due
            or time.monotonic()
            >= state.next_forecast
        ):
            execute(
                FORECASTING
            )

            state.next_forecast = (
                time.monotonic()
                + config.forecast_interval_seconds
            )

    except Exception as error:
        report["error"] = (
            f"{type(error).__name__}: {error}"
        )

        report["stop_required"] = True

    report["completed_stage_count"] = sum(
        stage["status"] == "COMPLETED"
        for stage in report["stages"]
    )

    report["failed_stage_count"] = sum(
        stage["status"] == "FAILED"
        for stage in report["stages"]
    )

    report["skipped_stage_count"] = sum(
        stage["status"] == "SKIPPED"
        for stage in report["stages"]
    )

    if report["stop_required"]:
        report["status"] = "STOP_REQUIRED"

    elif (
        report["failed_stage_count"]
        or report["skipped_stage_count"]
    ):
        report["status"] = (
            "COMPLETED_WITH_STAGE_ISSUES"
        )

    elif report["completed_stage_count"]:
        report["status"] = "COMPLETED"

    else:
        report["status"] = "NO_STAGES_DUE"

    report["dataset_refresh_ready"] = (
        state.refresh_ready
    )

    report["completed_at"] = (
        utc_now().isoformat()
    )

    report["duration_seconds"] = round(
        time.monotonic()
        - started_monotonic,
        6,
    )

    report["scheduler_report_sha256"] = (
        canonical_sha256(report)
    )

    report_path = (
        tick_directory
        / "scheduler_report.json"
    )

    persist_scheduler_report(
        report_path,
        report,
    )

    return report


def print_tick_summary(
    report: dict,
    run_root: Path,
) -> None:
    """Display the scheduler result."""

    keys = (
        "scheduler_version",
        "run_id",
        "source_origin",
        "status",
        "execution_mode",
        "duration_seconds",
        "completed_stage_count",
        "failed_stage_count",
        "skipped_stage_count",
        "dataset_refresh_ready",
        "stop_required",
        "automatic_warning_authorized",
        "production_approval",
        "error",
        "scheduler_report_sha256",
    )

    summary = {
        key: report[key]
        for key in keys
    }

    print(
        json.dumps(
            summary,
            indent=4,
        ),
        flush=True,
    )

    print(
        "Scheduler report: "
        f"{run_root / report['run_id'] / 'scheduler_report.json'}",
        flush=True,
    )


def run_scheduler(
    *,
    profile_path: Path,
    config: AutonomousSchedulerConfig,
    options: ExecutionOptions,
    continuous: bool = False,
    maximum_ticks: int | None = None,
) -> int:
    """Run a single scheduler tick or a continuous development service."""

    options.validate()

    if maximum_ticks is not None:
        if (
            isinstance(maximum_ticks, bool)
            or not isinstance(
                maximum_ticks,
                int,
            )
            or maximum_ticks <= 0
        ):
            raise ValueError(
                "Maximum ticks must be a positive integer."
            )

    profile_path = resolve_project_path(
        profile_path
    )

    profile = load_scheduler_profile(
        profile_path
    )

    live_root = resolve_project_path(
        profile["storage_paths"][
            "live_snapshots"
        ]
    )

    run_root = (
        live_root
        / "autonomous_scheduler_runs"
    )

    state = SchedulerState()

    ticks = 0

    latest_exit_code = 0

    with scheduler_execution_lock(
        run_root
    ):
        print(
            "[C3] Autonomous scheduler started.",
            flush=True,
        )

        print(
            f"[C3] Source: "
            f"{profile['source_origin']}",
            flush=True,
        )

        try:
            while True:
                report = run_scheduler_tick(
                    profile=profile,
                    profile_path=profile_path,
                    config=config,
                    options=options,
                    state=state,
                    run_root=run_root,
                )

                print_tick_summary(
                    report,
                    run_root,
                )

                ticks += 1

                latest_exit_code = (
                    0
                    if report["status"] == "COMPLETED"
                    else 1
                )

                if report["stop_required"]:
                    return 1

                if not continuous:
                    return latest_exit_code

                if (
                    maximum_ticks is not None
                    and ticks >= maximum_ticks
                ):
                    return latest_exit_code

                delay = max(
                    0.0,
                    (
                        state.next_due()
                        - time.monotonic()
                    ),
                )

                print(
                    f"[C3] Next scheduled execution "
                    f"in {delay:.1f} seconds.",
                    flush=True,
                )

                time.sleep(
                    delay
                )

        except KeyboardInterrupt:
            print(
                "\n[C3] Scheduler interrupted.",
                flush=True,
            )

            return 130


def main() -> None:
    """C3 autonomous scheduler command-line interface."""

    parser = argparse.ArgumentParser(
        description=(
            "GeoNex C3 autonomous forecasting "
            "and learning scheduler"
        )
    )

    parser.add_argument(
        "--profile",
        type=Path,
        default=DEFAULT_PROFILE_PATH,
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
    )

    mode = parser.add_mutually_exclusive_group()

    mode.add_argument(
        "--once",
        action="store_true",
        help="Run one scheduler tick.",
    )

    mode.add_argument(
        "--continuous",
        action="store_true",
        help="Continue running scheduled cycles.",
    )

    parser.add_argument(
        "--maximum-ticks",
        type=int,
        default=None,
        help="Limit the number of scheduler ticks.",
    )

    parser.add_argument(
        "--execute-development",
        action="store_true",
    )

    parser.add_argument(
        "--confirm-holdout-history-reviewed",
        action="store_true",
    )

    parser.add_argument(
        "--apply-development",
        action="store_true",
    )

    parser.add_argument(
        "--trust-local-models",
        action="store_true",
    )

    parser.add_argument(
        "--record-development-forecasts",
        action="store_true",
    )

    args = parser.parse_args()

    config = load_autonomous_scheduler_config(
        resolve_project_path(
            args.config
        )
    )

    options = ExecutionOptions(
        execute_development=(
            args.execute_development
        ),
        confirm_holdout_history_reviewed=(
            args.confirm_holdout_history_reviewed
        ),
        apply_development=(
            args.apply_development
        ),
        trust_local_models=(
            args.trust_local_models
        ),
        record_development_forecasts=(
            args.record_development_forecasts
        ),
    )

    exit_code = run_scheduler(
        profile_path=args.profile,
        config=config,
        options=options,
        continuous=args.continuous,
        maximum_ticks=args.maximum_ticks,
    )

    raise SystemExit(
        exit_code
    )


if __name__ == "__main__":
    main()