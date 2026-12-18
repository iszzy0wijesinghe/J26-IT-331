"""Automated historical forecasting lifecycle for GeoNex C3."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.forecast_horizon_planner import (
    CapabilityReport,
    load_capability_report,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.hollin_hill_experiment import (
    DEFAULT_OUTPUT_ROOT,
    DEFAULT_SOURCE,
    write_report,
)
from components.c3_forecasting.hollin_hill_ingestion import (
    build_hollin_hill_replay_config,
    ingest_hollin_hill_moisture,
)
from components.c3_forecasting.replay_features import (
    ReplayFeatureEngineer,
)
from components.c3_forecasting.research_forecast_executor import (
    execute_research_forecasts,
    persistence_model_identity,
)
from components.c3_forecasting.research_forecast_reconciliation import (
    parse_timestamp,
    reconcile_forecast_timeline,
    validate_tolerance,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)
from components.c3_forecasting.research_performance_monitor import (
    PerformancePolicy,
    build_performance_report,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

LIFECYCLE_VERSION = "1.0.0"


def validate_positive_integer(
    value: int,
    *,
    name: str,
) -> None:
    """Validate positive workload parameters."""

    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def selected_sensor_capabilities(
    report: CapabilityReport,
    *,
    zone_ids: list[str] | None = None,
    sensor_ids: list[str] | None = None,
):
    """Select unique sensor capabilities for the lifecycle."""

    selected = []

    seen = set()

    allowed_zones = set(zone_ids) if zone_ids is not None else None

    allowed_sensors = set(sensor_ids) if sensor_ids is not None else None

    for capability in report.sensors:
        if allowed_zones is not None and capability.zone_id not in allowed_zones:
            continue

        if allowed_sensors is not None and capability.sensor_instance_id not in allowed_sensors:
            continue

        key = (
            capability.zone_id,
            capability.sensor_instance_id,
        )

        if key in seen:
            raise ValueError("Ambiguous sensor capability records")

        seen.add(key)

        selected.append(capability)

    if not selected:
        raise ValueError("No research sensors selected")

    if allowed_zones is not None:
        missing_zones = allowed_zones - {item.zone_id for item in selected}

        if missing_zones:
            raise ValueError(f"Requested zones unavailable: {sorted(missing_zones)}")

    if allowed_sensors is not None:
        missing_sensors = allowed_sensors - {item.sensor_instance_id for item in selected}

        if missing_sensors:
            raise ValueError(f"Requested sensors unavailable: {sorted(missing_sensors)}")

    return sorted(
        selected,
        key=lambda item: (
            item.zone_id,
            item.sensor_instance_id,
        ),
    )


def estimate_lifecycle_workload(
    *,
    report: CapabilityReport,
    start_time: datetime,
    end_time: datetime,
    origin_stride_seconds: int,
    zone_ids: list[str] | None = None,
    sensor_ids: list[str] | None = None,
) -> dict:
    """Estimate the potential historical forecasting workload."""

    start_time = parse_timestamp(start_time)

    end_time = parse_timestamp(end_time)

    if start_time >= end_time:
        raise ValueError("Lifecycle start must precede end")

    validate_positive_integer(
        origin_stride_seconds,
        name="Origin stride",
    )

    capabilities = selected_sensor_capabilities(
        report,
        zone_ids=zone_ids,
        sensor_ids=sensor_ids,
    )

    duration = end_time - start_time

    step = timedelta(seconds=origin_stride_seconds)

    origins, remainder = divmod(
        duration,
        step,
    )

    if remainder:
        origins += 1

    qualified_points_per_origin = sum(
        len(capability.qualified_research_horizons_seconds) for capability in capabilities
    )

    return {
        "forecast_origins": origins,
        "sensor_count": len(capabilities),
        "forecast_jobs": (origins * len(capabilities)),
        "qualified_points_per_origin": (qualified_points_per_origin),
        "potential_forecasts": (origins * qualified_points_per_origin),
    }


def generate_lifecycle_origins(
    *,
    start_time: datetime,
    end_time: datetime,
    origin_stride_seconds: int,
):
    """Generate chronological forecast origins."""

    start_time = parse_timestamp(start_time)

    end_time = parse_timestamp(end_time)

    if start_time >= end_time:
        raise ValueError("Lifecycle start must precede end")

    validate_positive_integer(
        origin_stride_seconds,
        name="Origin stride",
    )

    current = start_time

    step = timedelta(seconds=origin_stride_seconds)

    while current < end_time:
        yield current

        current += step


def write_json_line(
    handle,
    content: dict,
) -> None:
    """Append one complete JSON record to a local experiment file."""

    handle.write(
        json.dumps(
            content,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    )


def run_research_lifecycle(
    *,
    report: CapabilityReport,
    replay: HistoricalReplayEngine,
    feature_engineer: ReplayFeatureEngineer,
    baseline: BaselineForecaster,
    registry: SensorRegistry,
    start_time: datetime,
    end_time: datetime,
    evaluation_label_cutoff: datetime,
    as_of: datetime,
    origin_stride_seconds: int,
    tolerances: dict[tuple[str, str], float],
    policies: dict[tuple[str, str], PerformancePolicy],
    output_directory: str | Path,
    maximum_jobs: int,
    maximum_forecasts: int,
    zone_ids: list[str] | None = None,
    sensor_ids: list[str] | None = None,
    source_file_sha256: str | None = None,
) -> dict:
    """Execute and reconcile chronological research forecast jobs."""

    started = perf_counter()

    start_time = parse_timestamp(start_time)

    end_time = parse_timestamp(end_time)

    evaluation_label_cutoff = parse_timestamp(evaluation_label_cutoff)

    as_of = parse_timestamp(as_of)

    if start_time < evaluation_label_cutoff:
        raise ValueError("Lifecycle starts before qualification label cutoff")

    validate_positive_integer(
        maximum_jobs,
        name="Maximum jobs",
    )

    validate_positive_integer(
        maximum_forecasts,
        name="Maximum forecasts",
    )

    workload = estimate_lifecycle_workload(
        report=report,
        start_time=start_time,
        end_time=end_time,
        origin_stride_seconds=origin_stride_seconds,
        zone_ids=zone_ids,
        sensor_ids=sensor_ids,
    )

    if workload["forecast_jobs"] > maximum_jobs:
        raise ValueError("Lifecycle exceeds maximum job budget")

    if workload["potential_forecasts"] > maximum_forecasts:
        raise ValueError("Lifecycle exceeds maximum forecast budget")

    origins = tuple(
        generate_lifecycle_origins(
            start_time=start_time,
            end_time=end_time,
            origin_stride_seconds=(origin_stride_seconds),
        )
    )

    if as_of < origins[-1]:
        raise ValueError("Reconciliation cutoff precedes final forecast origin")

    capabilities = selected_sensor_capabilities(
        report,
        zone_ids=zone_ids,
        sensor_ids=sensor_ids,
    )

    for capability in capabilities:
        key = (
            capability.family,
            capability.canonical_unit,
        )

        if key not in tolerances:
            raise ValueError(f"Missing reconciliation tolerance: {key}")

        validate_tolerance(tolerances[key])

        if key not in policies:
            raise ValueError(f"Missing performance monitoring policy: {key}")

    directory = Path(output_directory)

    directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    manifest_path = directory / "lifecycle_manifest.json"

    manifest = {
        "lifecycle_version": (LIFECYCLE_VERSION),
        "assessment_context": "RETROSPECTIVE",
        "status": "RUNNING",
        "created_at": datetime.now(UTC).isoformat(),
        "split_sha256": report.split_sha256,
        "source_file_sha256": (source_file_sha256),
        "start_time": start_time.isoformat(),
        "end_time_exclusive": (end_time.isoformat()),
        "evaluation_label_cutoff": (evaluation_label_cutoff.isoformat()),
        "reconciliation_as_of": (as_of.isoformat()),
        "origin_stride_seconds": (origin_stride_seconds),
        "workload": workload,
        "maximum_jobs": maximum_jobs,
        "maximum_forecasts": maximum_forecasts,
        "comparison_tolerances": [
            {
                "family": family,
                "unit": unit,
                "absolute_tolerance": tolerance,
            }
            for (
                family,
                unit,
            ), tolerance in sorted(tolerances.items())
        ],
        "performance_policies": [
            {
                "family": family,
                "unit": unit,
                "policy": policy.model_dump(mode="json"),
            }
            for (
                family,
                unit,
            ), policy in sorted(policies.items())
        ],
        "model_training_executed": False,
        "automatic_retraining_authorized": False,
        "production_approval": False,
    }

    write_report(
        manifest_path,
        manifest,
    )

    forecast_path = directory / "forecast_timelines.jsonl"

    reconciliation_path = directory / "reconciliation_reports.jsonl"

    counters = {
        "completed_jobs": 0,
        "jobs_without_forecast_points": 0,
        "total_forecasts": 0,
        "available_forecasts": 0,
        "unavailable_forecasts": 0,
        "reconciled_forecasts": 0,
        "pending_forecasts": 0,
        "other_unresolved_forecasts": 0,
    }

    reconciliation_reports = []

    try:
        print(
            json.dumps(workload, indent=4),
            flush=True,
        )

        with (
            forecast_path.open(
                "x",
                encoding="utf-8",
            ) as forecast_handle,
            reconciliation_path.open(
                "x",
                encoding="utf-8",
            ) as reconciliation_handle,
        ):
            for origin in origins:
                for capability in capabilities:
                    zone_id = capability.zone_id

                    sensor_id = capability.sensor_instance_id

                    # Reuse the existing numerical
                    # forecast executor.
                    timeline = execute_research_forecasts(
                        report=report,
                        replay=replay,
                        feature_engineer=(feature_engineer),
                        baseline=baseline,
                        zone_id=zone_id,
                        required_sensors=[sensor_id],
                        forecast_origin=origin,
                        evaluation_label_cutoff=(evaluation_label_cutoff),
                    )

                    forecast_count = timeline["total_forecasts"]

                    if counters["total_forecasts"] + forecast_count > maximum_forecasts:
                        raise ValueError("Actual forecasts exceed budget")

                    write_json_line(
                        forecast_handle,
                        timeline,
                    )

                    # Preserve the original prediction
                    # before evaluating actual observations.
                    forecast_handle.flush()

                    reconciliation = reconcile_forecast_timeline(
                        timeline=timeline,
                        replay=replay,
                        registry=registry,
                        as_of=as_of,
                        tolerances=tolerances,
                    )

                    if reconciliation["total_forecasts"] != forecast_count:
                        raise ValueError("Lifecycle reconciliation count mismatch")

                    write_json_line(
                        reconciliation_handle,
                        reconciliation,
                    )

                    reconciliation_handle.flush()

                    reconciliation_reports.append(reconciliation)

                    counters["completed_jobs"] += 1

                    if forecast_count == 0:
                        counters["jobs_without_forecast_points"] += 1

                    for field in (
                        "total_forecasts",
                        "available_forecasts",
                        "unavailable_forecasts",
                    ):
                        counters[field] += timeline[field]

                    for field in (
                        "reconciled_forecasts",
                        "pending_forecasts",
                        "other_unresolved_forecasts",
                    ):
                        counters[field] += reconciliation[field]

                    completed = counters["completed_jobs"]

                    if completed % 50 == 0 or completed == workload["forecast_jobs"]:
                        print(
                            f"Completed {completed}/"
                            f"{workload['forecast_jobs']} jobs; "
                            f"{counters['total_forecasts']} forecasts",
                            flush=True,
                        )

        performance = build_performance_report(
            reports=reconciliation_reports,
            as_of=as_of,
            policies=policies,
        )

        write_report(
            directory / "performance_report.json",
            performance,
        )

        manifest.update(
            {
                "status": "COMPLETED",
                "completed_at": datetime.now(UTC).isoformat(),
                **counters,
                "total_monitoring_groups": (performance["total_monitoring_groups"]),
                "insufficient_evidence_groups": (performance["insufficient_evidence_groups"]),
                "within_research_policy_groups": (performance["within_research_policy_groups"]),
                "review_required_groups": (performance["review_required_groups"]),
                "performance_report_sha256": (fingerprint(performance)),
                "elapsed_seconds": (perf_counter() - started),
            }
        )

        write_report(
            manifest_path,
            manifest,
        )

        return manifest

    except Exception as error:
        manifest.update(
            {
                "status": "FAILED",
                "error_type": type(error).__name__,
                "error_message": str(error),
                "elapsed_seconds": (perf_counter() - started),
                **counters,
            }
        )

        write_report(
            manifest_path,
            manifest,
        )

        raise


def main() -> None:
    """Execute the Hollin Hill research forecasting lifecycle."""

    parser = argparse.ArgumentParser(
        description=("GeoNex C3 automated historical forecasting lifecycle")
    )

    parser.add_argument(
        "--report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--csv",
        default=DEFAULT_SOURCE,
    )

    parser.add_argument(
        "--start",
        type=parse_timestamp,
        required=True,
    )

    parser.add_argument(
        "--end",
        type=parse_timestamp,
        required=True,
    )

    parser.add_argument(
        "--as-of",
        type=parse_timestamp,
        required=True,
    )

    parser.add_argument(
        "--stride",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--zone",
        action="append",
        default=None,
    )

    parser.add_argument(
        "--sensor",
        action="append",
        default=None,
    )

    parser.add_argument(
        "--maximum-jobs",
        type=int,
        default=1000,
    )

    parser.add_argument(
        "--maximum-forecasts",
        type=int,
        default=10000,
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path(DEFAULT_OUTPUT_ROOT),
    )

    parser.add_argument(
        "--absolute-tolerance",
        type=float,
        required=True,
    )

    parser.add_argument(
        "--policy-version",
        required=True,
    )

    parser.add_argument(
        "--minimum-examples",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--minimum-unique-targets",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--minimum-unique-origins",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--minimum-coverage",
        type=float,
        required=True,
    )

    parser.add_argument(
        "--maximum-mae",
        type=float,
        required=True,
    )

    parser.add_argument(
        "--maximum-outside-rate",
        type=float,
        required=True,
    )

    args = parser.parse_args()

    report = load_capability_report(args.report)

    qualification_manifest = json.loads(
        (args.report.parent / "experiment_manifest.json").read_text(encoding="utf-8-sig")
    )

    if (
        qualification_manifest["status"] != "COMPLETED"
        or qualification_manifest["assessment_context"] != "RETROSPECTIVE"
        or qualification_manifest["forecast_method"] != "PERSISTENCE"
        or qualification_manifest["production_approval"] is not False
    ):
        raise ValueError("Invalid qualification experiment")

    if qualification_manifest["split_sha256"] != report.split_sha256:
        raise ValueError("Qualification split identity mismatch")

    label_cutoff = parse_timestamp(qualification_manifest["label_cutoff"])

    if args.start < label_cutoff:
        raise ValueError("Lifecycle starts before qualification label cutoff")

    workload = estimate_lifecycle_workload(
        report=report,
        start_time=args.start,
        end_time=args.end,
        origin_stride_seconds=args.stride,
        zone_ids=args.zone,
        sensor_ids=args.sensor,
    )

    if (
        workload["forecast_jobs"] > args.maximum_jobs
        or workload["potential_forecasts"] > args.maximum_forecasts
    ):
        raise ValueError("Requested lifecycle exceeds workload budget")

    validate_tolerance(args.absolute_tolerance)

    policy = PerformancePolicy(
        policy_version=args.policy_version,
        minimum_examples=args.minimum_examples,
        minimum_unique_targets=(args.minimum_unique_targets),
        minimum_unique_origins=(args.minimum_unique_origins),
        minimum_coverage=args.minimum_coverage,
        maximum_mae=args.maximum_mae,
        maximum_outside_tolerance_rate=(args.maximum_outside_rate),
    )

    # Preserve the replay configuration used in
    # the original qualification experiment.
    replay_config = build_hollin_hill_replay_config(
        origin_stride_seconds=(qualification_manifest["origin_stride_seconds"]),
    )

    print(
        "Loading historical dataset once...",
        flush=True,
    )

    research = ingest_hollin_hill_moisture(
        args.csv,
        replay_config=replay_config,
    )

    if research.ingestion.source_file_sha256 != qualification_manifest["source_file_sha256"]:
        raise ValueError("Historical source fingerprint mismatch")

    observations = research.ingestion.observations

    if not observations:
        raise ValueError("Historical source contains no observations")

    earliest = min(observation.observed_at for observation in observations)

    latest = max(observation.observed_at for observation in observations)

    required_history_start = args.start - timedelta(seconds=replay_config.lookback_seconds)

    if required_history_start < earliest:
        raise ValueError("Insufficient historical lookback coverage")

    if args.as_of > latest:
        raise ValueError("Reconciliation cutoff exceeds source coverage")

    feature_engineer = ReplayFeatureEngineer(registry=research.registry)

    baseline = BaselineForecaster(registry=research.registry)

    if persistence_model_identity(baseline) != qualification_manifest["baseline_model_id"]:
        raise ValueError("Qualified persistence configuration mismatch")

    experiment_id = (
        "hh_lifecycle_" + datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid4().hex[:8]
    )

    directory = args.output_root / experiment_id

    result = run_research_lifecycle(
        report=report,
        replay=research.replay,
        feature_engineer=feature_engineer,
        baseline=baseline,
        registry=research.registry,
        start_time=args.start,
        end_time=args.end,
        evaluation_label_cutoff=label_cutoff,
        as_of=args.as_of,
        origin_stride_seconds=args.stride,
        tolerances={
            (
                "soil_moisture",
                "fraction",
            ): args.absolute_tolerance,
        },
        policies={
            (
                "soil_moisture",
                "fraction",
            ): policy,
        },
        output_directory=directory,
        maximum_jobs=args.maximum_jobs,
        maximum_forecasts=args.maximum_forecasts,
        zone_ids=args.zone,
        sensor_ids=args.sensor,
        source_file_sha256=(research.ingestion.source_file_sha256),
    )

    print(
        json.dumps(
            result,
            indent=4,
            allow_nan=False,
        ),
        flush=True,
    )

    print(
        "Lifecycle reports saved:",
        directory,
        flush=True,
    )


if __name__ == "__main__":
    main()
