"""Connect autonomous learning with C3 model adaptation policies."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.autonomous_learning_pipeline import (
    DEFAULT_PROFILE_PATH,
    create_run_directory,
    parse_timestamp,
    run_module,
    validate_profile,
    write_json,
)
from components.c3_forecasting.model_lifecycle_manager import (
    load_json,
    verify_checksum,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

ADAPTATION_VERSION = "autonomous-adaptation-pipeline-1.1.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("autonomous_adaptation_config.json")

ENVIRONMENTAL = "ENVIRONMENTAL"

LANDSLIDE = "LANDSLIDE"

SUPPORTED_KINDS = (
    ENVIRONMENTAL,
    LANDSLIDE,
)


class DatasetPatterns(BaseModel):
    """Configurable dataset discovery patterns."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    environmental_dataset: str = Field(min_length=1)

    environmental_split: str = Field(min_length=1)

    landslide_dataset: str = Field(min_length=1)

    landslide_split: str = Field(min_length=1)


class AutonomousAdaptationConfig(BaseModel):
    """Configuration for adaptive model planning and execution."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    policy_version: str

    stage_timeout_seconds: int = Field(gt=0)

    enable_environmental_adaptation: bool

    enable_landslide_adaptation: bool

    retraining_policy_path: str = Field(min_length=1)

    retraining_history_path: str = Field(min_length=1)

    lifecycle_state_path: str = Field(min_length=1)

    maximum_dataset_age_seconds: int = Field(gt=0)

    maximum_execution_dataset_age_seconds: int = Field(
        default=86400,
        gt=0,
    )

    maximum_learning_report_age_seconds: int = Field(
        default=3600,
        gt=0,
    )

    dataset_patterns: DatasetPatterns


def load_autonomous_adaptation_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> AutonomousAdaptationConfig:
    """Read the autonomous adaptation configuration."""

    return AutonomousAdaptationConfig.model_validate(load_json(Path(path)))


def validate_kind(
    kind: str,
) -> None:
    """Reject unsupported adaptation types."""

    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"Unsupported adaptation kind: {kind}")


def dataset_contract(
    kind: str,
    config: AutonomousAdaptationConfig,
) -> dict:
    """Return the existing dataset and split contracts."""

    validate_kind(kind)

    patterns = config.dataset_patterns

    if kind == ENVIRONMENTAL:
        return {
            "dataset_pattern": (patterns.environmental_dataset),
            "split_pattern": (patterns.environmental_split),
            "dataset_version": ("operational-dataset-1.0.0"),
            "split_version": ("operational-dataset-split-1.0.0"),
            "split_checksum_field": ("split_sha256"),
        }

    return {
        "dataset_pattern": (patterns.landslide_dataset),
        "split_pattern": (patterns.landslide_split),
        "dataset_version": ("landslide-dataset-builder-1.0.0"),
        "split_version": ("landslide-dataset-splitter-1.0.0"),
        "split_checksum_field": ("split_report_sha256"),
    }


def dataset_cutoff(
    kind: str,
    dataset: dict,
) -> datetime:
    """Read the original dataset evidence cutoff."""

    validate_kind(kind)

    if kind == ENVIRONMENTAL:
        return parse_timestamp(dataset["configuration"]["label_cutoff"])

    return parse_timestamp(dataset["dataset_as_of"])


def select_dataset_pair(
    *,
    kind: str,
    directory: Path,
    source_origin: str,
    config: AutonomousAdaptationConfig,
    as_of: datetime,
) -> dict | None:
    """Find the latest complete, verified dataset pair."""

    contract = dataset_contract(
        kind,
        config,
    )

    if not directory.is_dir():
        return None

    datasets = []

    for path in sorted(directory.glob(contract["dataset_pattern"])):
        if not path.is_file() or path.is_symlink():
            continue

        dataset = load_json(path)

        if dataset.get("source_origin") != source_origin:
            continue

        if dataset.get("dataset_version") != contract["dataset_version"]:
            continue

        verify_checksum(
            dataset,
            "dataset_sha256",
        )

        if dataset.get("production_approval") is not False:
            raise ValueError("Unexpected dataset approval")

        cutoff = dataset_cutoff(
            kind,
            dataset,
        )

        if cutoff > as_of:
            continue

        age = (as_of - cutoff).total_seconds()

        if age > config.maximum_dataset_age_seconds:
            continue

        datasets.append(
            {
                "path": path.resolve(),
                "document": dataset,
                "cutoff": cutoff,
                "age_seconds": age,
            }
        )

    if not datasets:
        return None

    splits = {}

    for path in sorted(directory.glob(contract["split_pattern"])):
        if not path.is_file() or path.is_symlink():
            continue

        split = load_json(path)

        if split.get("source_origin") != source_origin:
            continue

        if split.get("split_version") != contract["split_version"]:
            continue

        verify_checksum(
            split,
            contract["split_checksum_field"],
        )

        if split.get("production_approval") is not False:
            raise ValueError("Unexpected split approval")

        parent = split["parent_dataset_sha256"]

        splits.setdefault(
            parent,
            {},
        )[split[contract["split_checksum_field"]]] = {
            "path": path.resolve(),
            "document": split,
        }

    datasets.sort(
        key=lambda item: (
            item["cutoff"],
            item["document"]["dataset_sha256"],
        ),
        reverse=True,
    )

    for item in datasets:
        dataset = item["document"]

        matching = splits.get(
            dataset["dataset_sha256"],
            {},
        )

        if not matching:
            continue

        if len(matching) > 1:
            raise ValueError("Multiple distinct splits for the selected dataset; review required")

        split = next(iter(matching.values()))

        return {
            "kind": kind,
            "source_origin": source_origin,
            "dataset_path": str(item["path"]),
            "split_path": str(split["path"]),
            "dataset_sha256": dataset["dataset_sha256"],
            "split_sha256": split["document"][contract["split_checksum_field"]],
            "dataset_cutoff": (item["cutoff"].isoformat()),
            "dataset_age_seconds": (item["age_seconds"]),
        }

    return None


def load_learning_context(
    *,
    learning_path: Path,
    source_origin: str,
    as_of: datetime,
) -> dict:
    """Verify a successfully completed learning cycle."""

    learning = load_json(learning_path)

    verify_checksum(
        learning,
        "learning_report_sha256",
    )

    if learning.get("learning_version") != "autonomous-learning-pipeline-1.0.0":
        raise ValueError("Unsupported learning report version")

    if learning["source_origin"] != source_origin:
        raise ValueError("Learning report source mismatch")

    if learning["status"] not in {
        "COMPLETED_NO_LEARNING_EVIDENCE",
        "COMPLETED_LEARNING_EVIDENCE_AVAILABLE",
    }:
        raise ValueError("Learning cycle was not successful")

    if learning.get("error") is not None:
        raise ValueError("Learning cycle contains errors")

    if learning.get("production_approval") is not False:
        raise ValueError("Unexpected learning production approval")

    if parse_timestamp(learning["completed_at"]) > as_of:
        raise ValueError("Learning report is future-dated")

    return learning


def resolve_performance_context(
    *,
    kind: str,
    learning: dict,
    learning_directory: Path,
    source_origin: str,
) -> dict | None:
    """Read the performance report from this learning run."""

    validate_kind(kind)

    if kind == ENVIRONMENTAL:
        section = learning["environmental_learning"]

        checksum_field = "performance_monitor_sha256"

        version = "operational-performance-monitor-1.0.0"

    else:
        section = learning["landslide_learning"]

        checksum_field = "performance_report_sha256"

        version = "landslide-performance-monitor-1.0.0"

    raw_path = section.get("performance_report_path")

    if raw_path is None:
        return None

    original_path = Path(raw_path)

    if original_path.is_symlink():
        raise ValueError("Performance report symlink rejected")

    path = original_path.resolve()

    if path.parent != learning_directory.resolve():
        raise ValueError("Performance report outside learning run")

    report = load_json(path)

    verify_checksum(
        report,
        checksum_field,
    )

    if report.get("monitor_version") != version:
        raise ValueError("Performance report version mismatch")

    if report["source_origin"] != source_origin:
        raise ValueError("Performance report source mismatch")

    if report.get("production_approval") is not False:
        raise ValueError("Unexpected performance approval")

    return {
        "path": str(path),
        "sha256": report[checksum_field],
        "status": report["status"],
    }


def validate_execution_options(
    *,
    execute_development: bool,
    confirm_holdout_history_reviewed: bool,
    apply_development: bool,
) -> str:
    """Determine the explicitly requested execution mode."""

    if apply_development and not execute_development:
        raise ValueError("Lifecycle updates require development execution")

    if execute_development and not confirm_holdout_history_reviewed:
        raise ValueError(
            "Development execution requires confirmation "
            "that historical holdout usage has been reviewed"
        )

    if confirm_holdout_history_reviewed and not execute_development:
        raise ValueError("Holdout confirmation requires development execution")

    if apply_development:
        return "DEVELOPMENT_ADAPTATION"

    if execute_development:
        return "DEVELOPMENT_TRAINING"

    return "PLANNING"


def build_lifecycle_evidence_arguments(
    *,
    kind: str,
    profile: dict,
    learning: dict,
    learning_directory: Path,
) -> list[str]:
    """Connect verified prospective evidence to model lifecycle."""

    validate_kind(kind)

    arguments = []

    source_origin = profile["source_origin"]

    learning_cutoff = parse_timestamp(learning["learning_as_of"])

    learning_directory = learning_directory.resolve()

    if kind == ENVIRONMENTAL:
        live_directory = Path(profile["storage_paths"]["live_snapshots"]).resolve()

        ledger_path = live_directory / "operational_forecast_ledger.sqlite3"

        reconciliation_paths = learning["environmental_learning"].get(
            "reconciliation_reports",
            [],
        )

        if not reconciliation_paths:
            return arguments

        if not ledger_path.is_file():
            raise FileNotFoundError("Environmental forecast ledger unavailable")

        arguments.extend(
            [
                "--forecast-ledger",
                str(ledger_path),
            ]
        )

        seen_reports = set()

        for value in reconciliation_paths:
            original_path = Path(value)

            if original_path.is_symlink():
                raise ValueError("Reconciliation report symlink rejected")

            path = original_path.resolve()

            if path.parent != learning_directory:
                raise ValueError("Reconciliation report outside learning run")

            report = load_json(path)

            verify_checksum(
                report,
                "reconciliation_sha256",
            )

            if report["source_origin"] != source_origin:
                raise ValueError("Reconciliation source mismatch")

            if parse_timestamp(report["reconciled_as_of"]) > learning_cutoff:
                raise ValueError("Reconciliation postdates learning cutoff")

            identifier = report["reconciliation_sha256"]

            if identifier in seen_reports:
                continue

            seen_reports.add(identifier)

            arguments.extend(
                [
                    "--reconciliation-report",
                    str(path),
                ]
            )

        return arguments

    # Landslide prospective evidence.

    outcome_value = learning["policy"].get("landslide_outcome_report")

    reconciliation_value = learning["landslide_learning"].get("reconciliation_report_path")

    if outcome_value is None or reconciliation_value is None:
        return arguments

    ledger_path = Path(learning["policy"]["landslide_forecast_ledger"]).resolve()

    if not ledger_path.is_file():
        raise FileNotFoundError("Landslide forecast ledger unavailable")

    reconciliation_path = Path(reconciliation_value)

    if reconciliation_path.is_symlink():
        raise ValueError("Landslide reconciliation symlink rejected")

    reconciliation_path = reconciliation_path.resolve()

    if reconciliation_path.parent != learning_directory:
        raise ValueError("Landslide reconciliation outside learning run")

    reconciliation = load_json(reconciliation_path)

    verify_checksum(
        reconciliation,
        "reconciliation_report_sha256",
    )

    if reconciliation["source_origin"] != source_origin:
        raise ValueError("Landslide reconciliation source mismatch")

    if parse_timestamp(reconciliation["reconciled_as_of"]) > learning_cutoff:
        raise ValueError("Landslide reconciliation postdates learning cutoff")

    outcome_path = Path(outcome_value).resolve()

    outcome = load_json(outcome_path)

    verify_checksum(
        outcome,
        "outcome_report_sha256",
    )

    if outcome["outcome_report_sha256"] != reconciliation["parent_outcome_report_sha256"]:
        raise ValueError("Landslide outcome report changed after reconciliation")

    declared_source = outcome.get("target_source_origin")

    if declared_source is not None and declared_source != source_origin:
        raise ValueError("Landslide outcome source mismatch")

    if parse_timestamp(outcome["imported_as_of"]) > learning_cutoff:
        raise ValueError("Outcome catalog postdates learning cutoff")

    arguments.extend(
        [
            "--forecast-ledger",
            str(ledger_path),
            "--outcome-report",
            str(outcome_path),
        ]
    )

    return arguments


def run_adaptation_kind(
    *,
    kind: str,
    profile: dict,
    config: AutonomousAdaptationConfig,
    learning: dict,
    learning_directory: Path,
    run_directory: Path,
    as_of: datetime,
    execute_development: bool = False,
    confirm_holdout_history_reviewed: bool = False,
    apply_development: bool = False,
) -> dict:
    """Connect verified learning evidence to model policies."""

    validate_kind(kind)

    execution_mode = validate_execution_options(
        execute_development=execute_development,
        confirm_holdout_history_reviewed=(confirm_holdout_history_reviewed),
        apply_development=apply_development,
    )

    source_origin = profile["source_origin"]

    result = {
        "kind": kind,
        "status": "NOT_STARTED",
        "execution_mode": execution_mode,
        "dataset_pair": None,
        "performance_context": None,
        "retraining_report_path": None,
        "retraining_status": None,
        "lifecycle_report_path": None,
        "lifecycle_status": None,
        "eligible_training_group_count": 0,
        "development_example_count": 0,
        "new_development_example_count": 0,
        "performance_review_requested": False,
        "verified_candidate_count": 0,
        "active_model_count": 0,
        "models_trained": False,
        "state_persisted": False,
        "model_replacements_performed": False,
    }

    enabled = (
        config.enable_environmental_adaptation
        if kind == ENVIRONMENTAL
        else config.enable_landslide_adaptation
    )

    if not enabled:
        result["status"] = "DISABLED"

        return result

    # Discover a compatible historical dataset and split.

    pair = select_dataset_pair(
        kind=kind,
        directory=Path(profile["storage_paths"]["operational_datasets"]),
        source_origin=source_origin,
        config=config,
        as_of=as_of,
    )

    if pair is None:
        result["status"] = "NO_MATCHING_DATASET_PAIR"

        return result

    result["dataset_pair"] = pair

    # Actual training requires a fresher dataset
    # than ordinary adaptation planning.

    if execute_development:
        cutoff = parse_timestamp(pair["dataset_cutoff"])

        execution_dataset_age = (datetime.now(UTC) - cutoff).total_seconds()

        if execution_dataset_age < 0:
            raise ValueError("Training dataset cutoff is future-dated")

        result["execution_dataset_age_seconds"] = execution_dataset_age

        if execution_dataset_age > config.maximum_execution_dataset_age_seconds:
            result["status"] = "AWAITING_FRESH_TRAINING_DATASET"

            return result

    # Load the performance evidence generated by
    # the same autonomous learning cycle.

    performance = resolve_performance_context(
        kind=kind,
        learning=learning,
        learning_directory=learning_directory,
        source_origin=source_origin,
    )

    result["performance_context"] = performance

    # Validate prospective lifecycle evidence before
    # any training or persistent lifecycle execution.

    lifecycle_evidence_arguments = []

    if kind == ENVIRONMENTAL:
        lifecycle_evidence_arguments = build_lifecycle_evidence_arguments(
            kind=kind,
            profile=profile,
            learning=learning,
            learning_directory=learning_directory,
        )

    elif learning["landslide_learning"].get("reconciliation_report_path") is not None:
        lifecycle_evidence_arguments = build_lifecycle_evidence_arguments(
            kind=kind,
            profile=profile,
            learning=learning,
            learning_directory=learning_directory,
        )

    # Select the candidate model storage directory.

    model_root = Path(profile["storage_paths"]["candidate_models"])

    if kind == LANDSLIDE:
        model_root = model_root / "landslide"

    retraining_path = run_directory / (f"{kind.lower()}_retraining.json")

    # Build adaptive retraining arguments.

    arguments = [
        "--kind",
        kind,
        "--source-origin",
        source_origin,
        "--dataset",
        pair["dataset_path"],
        "--split",
        pair["split_path"],
        "--policy",
        config.retraining_policy_path,
        "--history",
        config.retraining_history_path,
        "--output-root",
        str(model_root),
    ]

    if performance is not None:
        arguments.extend(
            [
                "--performance-report",
                performance["path"],
            ]
        )

    if execute_development:
        arguments.append("--execute-development")

        if confirm_holdout_history_reviewed:
            arguments.append("--confirm-holdout-history-reviewed")

    # Run the existing adaptive retraining engine.

    retraining = run_module(
        module="adaptive_retraining_orchestrator",
        arguments=arguments,
        output_path=retraining_path,
        checksum_field="retraining_report_sha256",
        source_origin=source_origin,
        timeout_seconds=config.stage_timeout_seconds,
        run_directory=run_directory,
    )

    # Verify the retraining report identity.

    if retraining["kind"] != kind:
        raise ValueError("Retraining kind mismatch")

    if retraining["dataset_sha256"] != pair["dataset_sha256"]:
        raise ValueError("Retraining dataset mismatch")

    if retraining["split_sha256"] != pair["split_sha256"]:
        raise ValueError("Retraining split mismatch")

    if performance is not None:
        if retraining.get("monitor_sha256") != performance["sha256"]:
            raise ValueError("Retraining performance identity mismatch")

    # Ensure execution mode agrees with the request.

    if retraining.get("development_execution_requested") is not execute_development:
        raise ValueError("Retraining execution mode mismatch")

    models_trained = retraining.get("models_trained")

    if type(models_trained) is not bool:
        raise ValueError("Invalid retraining execution result")

    if not execute_development and models_trained:
        raise ValueError("Planning cycle unexpectedly trained models")

    if retraining.get("retraining_error") is not None:
        raise ValueError(f"Retraining policy contains errors: {retraining['retraining_error']}")

    # Preserve the actual retraining results.

    result["retraining_report_path"] = str(retraining_path)

    result["retraining_status"] = retraining["status"]

    result["eligible_training_group_count"] = retraining["eligible_training_group_count"]

    result["development_example_count"] = retraining["development_example_count"]

    result["new_development_example_count"] = retraining["new_development_example_count"]

    result["performance_review_requested"] = retraining["performance_review_requested"]

    result["models_trained"] = models_trained

    # Prepare model lifecycle execution.

    lifecycle_path = run_directory / (f"{kind.lower()}_lifecycle.json")

    lifecycle_arguments = [
        "--adaptive-report",
        str(retraining_path),
        "--dataset",
        pair["dataset_path"],
        "--split",
        pair["split_path"],
        "--registry-directory",
        profile["storage_paths"]["operational_models"],
        "--state",
        config.lifecycle_state_path,
    ]

    lifecycle_arguments.extend(lifecycle_evidence_arguments)

    if apply_development:
        lifecycle_arguments.append("--apply-development")

    # Run the existing model lifecycle manager.

    lifecycle = run_module(
        module="model_lifecycle_manager",
        arguments=lifecycle_arguments,
        output_path=lifecycle_path,
        checksum_field="lifecycle_report_sha256",
        source_origin=source_origin,
        timeout_seconds=config.stage_timeout_seconds,
        run_directory=run_directory,
    )

    if lifecycle["kind"] != kind:
        raise ValueError("Lifecycle kind mismatch")

    expected_dry_run = not apply_development

    if lifecycle.get("dry_run") is not expected_dry_run:
        raise ValueError("Lifecycle execution mode mismatch")

    state_persisted = lifecycle.get("state_persisted")

    model_replaced = lifecycle.get("development_model_replaced")

    if type(state_persisted) is not bool:
        raise ValueError("Invalid lifecycle state persistence result")

    if type(model_replaced) is not bool:
        raise ValueError("Invalid lifecycle replacement result")

    if not apply_development:
        if state_persisted:
            raise ValueError("Dry-run cycle modified lifecycle state")

        if model_replaced:
            raise ValueError("Dry-run cycle replaced an active model")

    if model_replaced and not state_persisted:
        raise ValueError("Model replacement reported without persistent lifecycle state")

    # Preserve the actual lifecycle results.

    result["lifecycle_report_path"] = str(lifecycle_path)

    result["lifecycle_status"] = lifecycle["status"]

    result["verified_candidate_count"] = lifecycle["verified_candidate_count"]

    result["active_model_count"] = lifecycle["active_model_count"]

    result["state_persisted"] = state_persisted

    result["model_replacements_performed"] = model_replaced

    result["status"] = (
        "DEVELOPMENT_ADAPTATION_COMPLETED" if execute_development else "ADAPTATION_REVIEW_COMPLETED"
    )

    return result


def run_autonomous_adaptation_cycle(
    *,
    profile: dict,
    config: AutonomousAdaptationConfig,
    learning_path: Path,
    run_root: Path | None = None,
    execute_development: bool = False,
    confirm_holdout_history_reviewed: bool = False,
    apply_development: bool = False,
) -> dict:
    """Run adaptive training and model lifecycle management."""

    validate_profile(profile)

    execution_mode = validate_execution_options(
        execute_development=execute_development,
        confirm_holdout_history_reviewed=(confirm_holdout_history_reviewed),
        apply_development=apply_development,
    )

    started_at = datetime.now(UTC)

    source_origin = profile["source_origin"]

    learning_path = learning_path.resolve()

    learning = load_learning_context(
        learning_path=learning_path,
        source_origin=source_origin,
        as_of=started_at,
    )

    learning_as_of = parse_timestamp(learning["learning_as_of"])

    if learning_as_of > started_at:
        raise ValueError("Learning evidence cutoff is future-dated")

    if execute_development:
        learning_age = (started_at - learning_as_of).total_seconds()

        if learning_age > config.maximum_learning_report_age_seconds:
            raise ValueError("Learning report expired for development execution")

    if run_root is None:
        run_root = Path(profile["storage_paths"]["live_snapshots"]) / "autonomous_adaptation_runs"

    run_directory = create_run_directory(
        run_root,
        source_origin,
    )

    report = {
        "adaptation_version": ADAPTATION_VERSION,
        "run_id": run_directory.name,
        "source_origin": source_origin,
        "started_at": started_at.isoformat(),
        "parent_learning_report_path": str(learning_path),
        "parent_learning_report_sha256": learning["learning_report_sha256"],
        "policy": config.model_dump(mode="json"),
        "status": "RUNNING",
        "execution_mode": execution_mode,
        "development_execution_requested": (execute_development),
        "holdout_history_review_acknowledged": (confirm_holdout_history_reviewed),
        "lifecycle_application_requested": (apply_development),
        "environmental": None,
        "landslide": None,
        "completed_kind_count": 0,
        "models_trained": False,
        "lifecycle_state_persisted": False,
        "model_promotions_performed": False,
        "partial_execution_requires_review": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "error": None,
    }

    try:
        for kind in SUPPORTED_KINDS:
            result = run_adaptation_kind(
                kind=kind,
                profile=profile,
                config=config,
                learning=learning,
                learning_directory=learning_path.parent,
                run_directory=run_directory,
                as_of=learning_as_of,
                execute_development=execute_development,
                confirm_holdout_history_reviewed=(confirm_holdout_history_reviewed),
                apply_development=apply_development,
            )

            report[kind.lower()] = result

            if result["status"] in {
                "ADAPTATION_REVIEW_COMPLETED",
                "DEVELOPMENT_ADAPTATION_COMPLETED",
            }:
                report["completed_kind_count"] += 1

            report["models_trained"] = report["models_trained"] or result["models_trained"]

            report["lifecycle_state_persisted"] = (
                report["lifecycle_state_persisted"] or result["state_persisted"]
            )

            report["model_promotions_performed"] = (
                report["model_promotions_performed"] or result["model_replacements_performed"]
            )

        if report["completed_kind_count"] == 0:
            report["status"] = (
                "COMPLETED_NO_EXECUTABLE_DATASET_PAIRS"
                if execute_development
                else "COMPLETED_NO_DATASET_PAIRS"
            )

        elif execute_development:
            report["status"] = "COMPLETED_DEVELOPMENT_ADAPTATION"

        else:
            report["status"] = "COMPLETED_ADAPTATION_REVIEW"

    except Exception as error:
        report["status"] = "FAILED"

        report["error"] = f"{type(error).__name__}: {error}"

        if execute_development:
            report["partial_execution_requires_review"] = True

            # A child process might have persisted an artifact
            # before failing or timing out. Do not report a
            # definitive negative result for unknown changes.

            if report["models_trained"] is not True:
                report["models_trained"] = None

            if apply_development:
                if report["lifecycle_state_persisted"] is not True:
                    report["lifecycle_state_persisted"] = None

                if report["model_promotions_performed"] is not True:
                    report["model_promotions_performed"] = None

    completed_at = datetime.now(UTC)

    report["completed_at"] = completed_at.isoformat()

    report["duration_seconds"] = (completed_at - started_at).total_seconds()

    report["adaptation_report_sha256"] = canonical_sha256(report)

    write_json(
        run_directory / "adaptation_report.json",
        report,
    )

    return report


def main() -> None:
    """Run C3 autonomous development adaptation."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 autonomous model adaptation"))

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
        "--learning-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--run-root",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--execute-development",
        action="store_true",
        help=("Execute eligible development training"),
    )

    parser.add_argument(
        "--confirm-holdout-history-reviewed",
        action="store_true",
        help=("Confirm that historical holdout usage has been reviewed"),
    )

    parser.add_argument(
        "--apply-development",
        action="store_true",
        help=("Apply eligible development model lifecycle updates"),
    )

    args = parser.parse_args()

    try:
        validate_execution_options(
            execute_development=args.execute_development,
            confirm_holdout_history_reviewed=(args.confirm_holdout_history_reviewed),
            apply_development=args.apply_development,
        )

    except ValueError as error:
        parser.error(str(error))

    report = run_autonomous_adaptation_cycle(
        profile=load_json(args.profile),
        config=load_autonomous_adaptation_config(args.config),
        learning_path=args.learning_report,
        run_root=args.run_root,
        execute_development=args.execute_development,
        confirm_holdout_history_reviewed=(args.confirm_holdout_history_reviewed),
        apply_development=args.apply_development,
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
