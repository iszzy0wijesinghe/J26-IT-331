"""Collect prospective learning evidence for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from components.c3_forecasting.model_lifecycle_manager import (
    load_json,
    verify_checksum,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

LEARNING_VERSION = "autonomous-learning-pipeline-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("autonomous_learning_config.json")

DEFAULT_PROFILE_PATH = Path(__file__).with_name("integration_profile.json")

SUPPORTED_SOURCES = {
    "PHYSICAL_DEMO",
    "SIMULATED",
    "SYNTHETIC",
}

ENVIRONMENTAL_INFERENCE_VERSION = "operational-ml-inference-1.0.0"

LIFECYCLE_INFERENCE_VERSION = "lifecycle-inference-1.0.0"


class EnvironmentalPerformanceConfig(BaseModel):
    """Configurable environmental monitoring policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
    )

    reference_window_size: int = Field(gt=0)

    recent_window_size: int = Field(gt=0)

    minimum_samples: int = Field(gt=0)

    minimum_coverage: float = Field(
        gt=0,
        le=1,
    )

    drift_mae_ratio: float = Field(gt=1)

    @model_validator(mode="after")
    def validate_window_sizes(
        self,
    ) -> EnvironmentalPerformanceConfig:

        if self.minimum_samples > self.reference_window_size:
            raise ValueError("Minimum samples exceed reference window size")

        if self.minimum_samples > self.recent_window_size:
            raise ValueError("Minimum samples exceed recent window size")

        return self


class AutonomousLearningConfig(BaseModel):
    """Settings for one prospective learning cycle."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    policy_version: str

    stage_timeout_seconds: int = Field(gt=0)

    enable_environmental_learning: bool

    enable_landslide_learning: bool

    landslide_forecast_ledger: str = Field(min_length=1)

    landslide_outcome_report: str | None = None

    landslide_performance_policy: str = Field(min_length=1)

    environmental_performance: EnvironmentalPerformanceConfig


def load_autonomous_learning_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> AutonomousLearningConfig:
    """Load the configurable learning policy."""

    return AutonomousLearningConfig.model_validate(load_json(Path(path)))


def parse_timestamp(
    value: str,
) -> datetime:
    """Read a timezone-aware timestamp."""

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")

    return parsed.astimezone(UTC)


def validate_profile(
    profile: dict,
) -> None:
    """Restrict execution to supported development sources."""

    if profile["environment"] != "DEVELOPMENT":
        raise ValueError("Only development profiles are supported")

    if profile["source_origin"] not in SUPPORTED_SOURCES:
        raise ValueError("Unsupported learning source")

    for field in (
        "golden_schema",
        "sensor_registry",
    ):
        if not profile["configuration_paths"].get(field):
            raise ValueError(f"Missing configuration path: {field}")

    if not profile["storage_paths"].get("live_snapshots"):
        raise ValueError("Missing live snapshot storage path")


def write_json(
    path: Path,
    document: dict,
) -> None:
    """Persist a new report without overwriting evidence."""

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open(
        "x",
        encoding="utf-8",
    ) as file:
        json.dump(
            document,
            file,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        file.write("\n")


def create_run_directory(
    root: Path,
    source_origin: str,
) -> Path:
    """Create an isolated directory for one learning cycle."""

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")

    run_id = f"c3_learning_{source_origin.lower()}_{timestamp}_{uuid4().hex[:8]}"

    directory = root / run_id

    directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    return directory.resolve()


def discover_environmental_reports(
    *,
    autonomous_run_root: Path,
    source_origin: str,
    as_of: datetime,
) -> list[dict]:
    """Discover native environmental forecast reports.

    Historical forecasts remain eligible for discovery
    even if a subsequent stage of their original cycle
    failed. Prospective issuance is checked separately
    through the forecast ledger.
    """

    discovered = {}

    if not autonomous_run_root.exists():
        return []

    pattern = f"c3_cycle_{source_origin.lower()}_*"

    cycle_directories = sorted(autonomous_run_root.glob(pattern))

    for directory in cycle_directories:
        if not directory.is_dir() or directory.is_symlink():
            continue

        for path in sorted(directory.glob("lifecycle_inference*.json")):
            if path.is_symlink():
                raise ValueError("Lifecycle report symlink rejected")

            lifecycle = load_json(path)

            if lifecycle.get("lifecycle_inference_version") != LIFECYCLE_INFERENCE_VERSION:
                continue

            verify_checksum(
                lifecycle,
                "lifecycle_inference_sha256",
            )

            if lifecycle["source_origin"] != source_origin:
                raise ValueError("Lifecycle source mismatch")

            if parse_timestamp(lifecycle["forecast_origin"]) > as_of:
                continue

            for item in lifecycle["native_reports"]:
                native = item["report"]

                if native.get("inference_version") != ENVIRONMENTAL_INFERENCE_VERSION:
                    continue

                verify_checksum(
                    native,
                    "inference_report_sha256",
                )

                if native["source_origin"] != source_origin:
                    raise ValueError("Environmental inference source mismatch")

                if native["snapshot_sha256"] != lifecycle["snapshot_sha256"]:
                    raise ValueError("Environmental inference snapshot mismatch")

                if parse_timestamp(native["forecast_origin"]) != parse_timestamp(
                    lifecycle["forecast_origin"]
                ):
                    raise ValueError("Environmental forecast origin mismatch")

                predictions = native["predictions"]

                if not predictions:
                    continue

                if not any(
                    parse_timestamp(prediction["target_at"]) <= as_of for prediction in predictions
                ):
                    continue

                snapshot_path = directory / "cross_sensor_snapshot.json"

                if not snapshot_path.is_file() or snapshot_path.is_symlink():
                    raise ValueError("Original forecast snapshot unavailable")

                snapshot = load_json(snapshot_path)

                verify_checksum(
                    snapshot,
                    "snapshot_sha256",
                )

                if snapshot["snapshot_sha256"] != native["snapshot_sha256"]:
                    raise ValueError("Original snapshot checksum mismatch")

                if snapshot["source_origin"] != source_origin:
                    raise ValueError("Original snapshot source mismatch")

                identifier = native["inference_report_sha256"]

                discovered.setdefault(
                    identifier,
                    {
                        "native_report": native,
                        "snapshot_path": snapshot_path.resolve(),
                        "parent_lifecycle_sha256": lifecycle["lifecycle_inference_sha256"],
                    },
                )

    return [discovered[key] for key in sorted(discovered)]


def run_module(
    *,
    module: str,
    arguments: list[str],
    output_path: Path,
    checksum_field: str,
    source_origin: str,
    timeout_seconds: int,
    run_directory: Path,
) -> dict:
    """Execute an existing C3 module and verify its report."""

    command = [
        sys.executable,
        "-u",
        "-m",
        f"components.c3_forecasting.{module}",
        *arguments,
        "--output",
        str(output_path),
    ]

    log_path = run_directory / (output_path.stem + ".log")

    with log_path.open(
        "x",
        encoding="utf-8",
    ) as log:
        result = subprocess.run(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=timeout_seconds,
            check=False,
        )

    if result.returncode != 0:
        raise RuntimeError(f"{module} failed with exit code {result.returncode}. See {log_path}")

    report = load_json(output_path)

    verify_checksum(
        report,
        checksum_field,
    )

    if report.get("source_origin") != source_origin:
        raise ValueError(f"{module}: source mismatch")

    if report.get("production_approval") is not False:
        raise ValueError(f"{module}: unexpected production approval")

    return report


def run_environmental_learning(
    *,
    profile: dict,
    config: AutonomousLearningConfig,
    run_directory: Path,
    as_of: datetime,
) -> dict:
    """Reconcile matured environmental predictions."""

    source_origin = profile["source_origin"]

    live_directory = Path(profile["storage_paths"]["live_snapshots"]).resolve()

    ledger_path = live_directory / "operational_forecast_ledger.sqlite3"

    result = {
        "status": "NOT_STARTED",
        "discovered_report_count": 0,
        "reconciliation_report_count": 0,
        "reconciled_prediction_count": 0,
        "eligible_learning_sample_count": 0,
        "reconciliation_reports": [],
        "issuance_review_reports": [],
        "performance_report_path": None,
        "performance_status": None,
    }

    if not config.enable_environmental_learning:
        result["status"] = "DISABLED"

        return result

    discovered = discover_environmental_reports(
        autonomous_run_root=(live_directory / "autonomous_runs"),
        source_origin=source_origin,
        as_of=as_of,
    )

    result["discovered_report_count"] = len(discovered)

    if not discovered:
        result["status"] = "NO_MATURED_ENVIRONMENTAL_REPORTS"

        return result

    if not ledger_path.is_file():
        result["status"] = "AWAITING_PROSPECTIVE_FORECAST_LEDGER"

        return result

    reconciliation_paths = []

    for index, item in enumerate(
        discovered,
        start=1,
    ):
        native = item["native_report"]

        native_path = run_directory / (f"environmental_native_{index:06d}.json")

        write_json(
            native_path,
            native,
        )

        reconciliation_path = run_directory / (f"environmental_reconciliation_{index:06d}.json")

        reconciliation = run_module(
            module="operational_forecast_reconciliation",
            arguments=[
                "--inference-report",
                str(native_path),
                "--snapshot",
                str(item["snapshot_path"]),
                "--registry",
                profile["configuration_paths"]["sensor_registry"],
                "--golden-schema",
                profile["configuration_paths"]["golden_schema"],
                "--as-of",
                as_of.isoformat(),
            ],
            output_path=reconciliation_path,
            checksum_field="reconciliation_sha256",
            source_origin=source_origin,
            timeout_seconds=config.stage_timeout_seconds,
            run_directory=run_directory,
        )

        if reconciliation["parent_inference_report_sha256"] != native["inference_report_sha256"]:
            raise ValueError("Reconciliation parent mismatch")

        review_path = run_directory / (f"environmental_review_{index:06d}.json")

        review = run_module(
            module="operational_forecast_ledger",
            arguments=[
                "review",
                "--reconciliation-report",
                str(reconciliation_path),
                "--ledger",
                str(ledger_path),
            ],
            output_path=review_path,
            checksum_field="issuance_review_sha256",
            source_origin=source_origin,
            timeout_seconds=config.stage_timeout_seconds,
            run_directory=run_directory,
        )

        if review["parent_reconciliation_sha256"] != reconciliation["reconciliation_sha256"]:
            raise ValueError("Issuance review parent mismatch")

        result["reconciled_prediction_count"] += reconciliation["reconciled_prediction_count"]

        result["eligible_learning_sample_count"] += review["eligible_development_calibration_count"]

        result["reconciliation_reports"].append(str(reconciliation_path))

        result["issuance_review_reports"].append(str(review_path))

        reconciliation_paths.append(str(reconciliation_path))

    result["reconciliation_report_count"] = len(reconciliation_paths)

    policy = config.environmental_performance

    performance_path = run_directory / "environmental_performance.json"

    performance = run_module(
        module="operational_performance_monitor",
        arguments=[
            "--ledger",
            str(ledger_path),
            "--source-origin",
            source_origin,
            "--reference-window-size",
            str(policy.reference_window_size),
            "--recent-window-size",
            str(policy.recent_window_size),
            "--minimum-samples",
            str(policy.minimum_samples),
            "--minimum-coverage",
            str(policy.minimum_coverage),
            "--drift-mae-ratio",
            str(policy.drift_mae_ratio),
            "--reconciliation-reports",
            *reconciliation_paths,
        ],
        output_path=performance_path,
        checksum_field="performance_monitor_sha256",
        source_origin=source_origin,
        timeout_seconds=config.stage_timeout_seconds,
        run_directory=run_directory,
    )

    result["performance_report_path"] = str(performance_path)

    result["performance_status"] = performance["status"]

    result["status"] = (
        "ENVIRONMENTAL_LEARNING_EVIDENCE_AVAILABLE"
        if result["eligible_learning_sample_count"] > 0
        else "NO_ELIGIBLE_ENVIRONMENTAL_LEARNING_EVIDENCE"
    )

    return result


def run_landslide_learning(
    *,
    profile: dict,
    config: AutonomousLearningConfig,
    run_directory: Path,
    as_of: datetime,
) -> dict:
    """Evaluate issued landslide forecasts against outcomes."""

    source_origin = profile["source_origin"]

    result = {
        "status": "NOT_STARTED",
        "processed_forecast_count": 0,
        "scored_candidate_forecast_count": 0,
        "reconciliation_report_path": None,
        "performance_report_path": None,
        "performance_status": None,
    }

    if not config.enable_landslide_learning:
        result["status"] = "DISABLED"

        return result

    if config.landslide_outcome_report is None:
        result["status"] = "AWAITING_VERIFIED_LANDSLIDE_OUTCOMES"

        return result

    ledger_path = Path(config.landslide_forecast_ledger).resolve()

    outcome_path = Path(config.landslide_outcome_report).resolve()

    if not outcome_path.is_file():
        raise FileNotFoundError(outcome_path)

    if not ledger_path.is_file():
        result["status"] = "AWAITING_LANDSLIDE_FORECAST_LEDGER"

        return result

    reconciliation_path = run_directory / "landslide_reconciliation.json"

    reconciliation = run_module(
        module="landslide_forecast_reconciliation",
        arguments=[
            "--ledger",
            str(ledger_path),
            "--outcome-report",
            str(outcome_path),
            "--source-origin",
            source_origin,
            "--as-of",
            as_of.isoformat(),
        ],
        output_path=reconciliation_path,
        checksum_field=("reconciliation_report_sha256"),
        source_origin=source_origin,
        timeout_seconds=config.stage_timeout_seconds,
        run_directory=run_directory,
    )

    result["processed_forecast_count"] = reconciliation["processed_forecast_count"]

    result["scored_candidate_forecast_count"] = reconciliation["scored_candidate_forecast_count"]

    result["reconciliation_report_path"] = str(reconciliation_path)

    performance_path = run_directory / "landslide_performance.json"

    performance = run_module(
        module="landslide_performance_monitor",
        arguments=[
            "--reports",
            str(reconciliation_path),
            "--source-origin",
            source_origin,
            "--policy",
            config.landslide_performance_policy,
            "--as-of",
            as_of.isoformat(),
        ],
        output_path=performance_path,
        checksum_field="performance_report_sha256",
        source_origin=source_origin,
        timeout_seconds=config.stage_timeout_seconds,
        run_directory=run_directory,
    )

    result["performance_report_path"] = str(performance_path)

    result["performance_status"] = performance["status"]

    result["status"] = (
        "LANDSLIDE_LEARNING_EVIDENCE_AVAILABLE"
        if result["scored_candidate_forecast_count"] > 0
        else "NO_ELIGIBLE_LANDSLIDE_LEARNING_EVIDENCE"
    )

    return result


def run_autonomous_learning_cycle(
    *,
    profile: dict,
    config: AutonomousLearningConfig,
    run_root: Path | None = None,
) -> dict:
    """Execute one isolated learning-evidence cycle."""

    validate_profile(profile)

    source_origin = profile["source_origin"]

    if run_root is None:
        run_root = Path(profile["storage_paths"]["live_snapshots"]) / "autonomous_learning_runs"

    run_directory = create_run_directory(
        run_root,
        source_origin,
    )

    started_at = datetime.now(UTC)

    report = {
        "learning_version": LEARNING_VERSION,
        "run_id": run_directory.name,
        "source_origin": source_origin,
        "started_at": started_at.isoformat(),
        "learning_as_of": started_at.isoformat(),
        "status": "RUNNING",
        "policy": config.model_dump(mode="json"),
        "environmental_learning": None,
        "landslide_learning": None,
        "learning_evidence_available": False,
        "automatic_learning_performed": False,
        "models_retrained": False,
        "model_promotions_performed": False,
        "original_forecasts_modified": False,
        "golden_observations_modified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "error": None,
    }

    try:
        environmental = run_environmental_learning(
            profile=profile,
            config=config,
            run_directory=run_directory,
            as_of=started_at,
        )

        report["environmental_learning"] = environmental

        landslide = run_landslide_learning(
            profile=profile,
            config=config,
            run_directory=run_directory,
            as_of=started_at,
        )

        report["landslide_learning"] = landslide

        evidence_available = (
            environmental["eligible_learning_sample_count"] > 0
            or landslide["scored_candidate_forecast_count"] > 0
        )

        report["learning_evidence_available"] = evidence_available

        report["status"] = (
            "COMPLETED_LEARNING_EVIDENCE_AVAILABLE"
            if evidence_available
            else "COMPLETED_NO_LEARNING_EVIDENCE"
        )

    except Exception as error:
        report["status"] = "FAILED"

        report["error"] = f"{type(error).__name__}: {error}"

    finished_at = datetime.now(UTC)

    report["completed_at"] = finished_at.isoformat()

    report["duration_seconds"] = (finished_at - started_at).total_seconds()

    report["learning_report_sha256"] = canonical_sha256(report)

    write_json(
        run_directory / "learning_report.json",
        report,
    )

    return report


def main() -> None:
    """Run the autonomous learning cycle from the CLI."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 autonomous learning evidence cycle"))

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

    parser.add_argument(
        "--run-root",
        type=Path,
        default=None,
    )

    args = parser.parse_args()

    profile = load_json(args.profile)

    config = load_autonomous_learning_config(args.config)

    report = run_autonomous_learning_cycle(
        profile=profile,
        config=config,
        run_root=args.run_root,
    )

    print(
        json.dumps(
            report,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )
    )

    if report["status"] == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
