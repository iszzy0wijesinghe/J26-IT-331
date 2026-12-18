"""Real historical persistence experiments for GeoNex C3."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.forecast_selection import (
    ForecastScope,
    QualificationPolicy,
)
from components.c3_forecasting.hollin_hill_experiment import (
    DEFAULT_END,
    DEFAULT_OUTPUT_ROOT,
    DEFAULT_SOURCE,
    DEFAULT_START,
    estimate_workload,
    parse_utc_datetime,
    validate_experiment_window,
    write_report,
)
from components.c3_forecasting.hollin_hill_ingestion import (
    build_hollin_hill_replay_config,
    ingest_hollin_hill_moisture,
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.research_baseline_qualification import (
    qualify_research_persistence,
)
from components.c3_forecasting.research_dataset_builder import (
    ResearchDatasetBuilder,
)
from components.c3_forecasting.research_identity import (
    canonical_value,
    examples_fingerprint,
    fingerprint,
    research_split_fingerprint,
)
from components.c3_forecasting.research_ml_adapter import (
    ResearchMLInput,
)
from components.c3_forecasting.research_splitter import (
    ResearchChronologicalSplitter,
    ResearchDatasetSplit,
)

EXPERIMENT_VERSION = "1.0.0"

REPORT_VERSION = "1.0.0"


def build_sensor_capability_report(
    group_results: list[dict],
) -> list[dict]:
    """Summarize qualified horizons without extrapolation."""

    grouped = defaultdict(list)

    for result in group_results:
        metadata = dict(result["group"])

        metadata.pop("horizon_seconds")

        key = fingerprint(metadata)

        grouped[key].append(result)

    sensors = []

    for results in grouped.values():
        ordered = sorted(
            results,
            key=lambda item: item["scope"]["horizon_seconds"],
        )

        metadata = dict(ordered[0]["group"])

        metadata.pop("horizon_seconds")

        tested = []
        qualified = []
        unavailable = []
        horizon_results = []

        seen_horizons = set()

        for result in ordered:
            horizon = result["scope"]["horizon_seconds"]

            if horizon in seen_horizons:
                raise ValueError("Duplicate sensor capability horizon")

            seen_horizons.add(horizon)

            decision = result["decision"]

            validation = result["validation"]

            independent_test = result["independent_test"]

            tested.append(horizon)

            is_qualified = decision["status"] == "RESEARCH_QUALIFIED"

            if is_qualified:
                qualified.append(horizon)

            else:
                unavailable.append(horizon)

            horizon_results.append(
                {
                    "horizon_seconds": horizon,
                    "status": decision["status"],
                    "selected_method": (decision["selected_method"]),
                    "selected_model_id": (decision["selected_model_id"]),
                    "validation_mae": validation["mae"],
                    "validation_rmse": validation["rmse"],
                    "validation_coverage": (validation["coverage"]),
                    "test_mae": independent_test["mae"],
                    "test_rmse": independent_test["rmse"],
                    "test_coverage": (independent_test["coverage"]),
                    "test_unique_targets": (independent_test["unique_targets"]),
                    "test_unique_origins": (independent_test["unique_origins"]),
                    "validation_issues": (validation["issues"]),
                    "test_issues": (independent_test["issues"]),
                    "rejection_reasons": (decision["baseline_rejection_reasons"]),
                    "production_approval": False,
                }
            )

        sensors.append(
            {
                **metadata,
                "evaluated_horizons_seconds": tested,
                "qualified_research_horizons_seconds": (qualified),
                "unavailable_horizons_seconds": (unavailable),
                "longest_qualified_horizon_seconds": (max(qualified) if qualified else None),
                "horizon_results": horizon_results,
                "operationally_supported_horizons": [],
                "production_approval": False,
            }
        )

    return sorted(
        sensors,
        key=lambda item: (
            item["zone_id"],
            item["sensor_instance_id"],
            fingerprint(item),
        ),
    )


def evaluate_research_baseline(
    *,
    split: ResearchDatasetSplit,
    baseline: BaselineForecaster,
    policies: dict[
        tuple[str, str],
        QualificationPolicy,
    ],
) -> dict:
    """Qualify persistence for every available research group."""

    if "persistence" not in baseline.config.enabled_models:
        raise ValueError("Persistence forecasting is disabled")

    registry_sha256 = configuration_digest(baseline.registry.config)

    if registry_sha256 != split.dataset.registry_sha256:
        raise ValueError("Research registry snapshot mismatch")

    # This also validates the original dataset,
    # partition accounting and leakage boundaries.
    split_sha256 = research_split_fingerprint(split)

    dataset_sha256 = fingerprint(
        {
            "dataset_version": (split.dataset.dataset_version),
            "dataset_ids": sorted(split.dataset.dataset_ids),
            "source_file_hashes": sorted(split.dataset.source_file_hashes),
            "registry_sha256": registry_sha256,
            "examples_sha256": (examples_fingerprint(split.dataset.examples)),
        }
    )

    baseline_configuration = baseline.config.model_dump(mode="json")

    baseline_configuration_sha256 = fingerprint(baseline_configuration)

    baseline_model_id = "persistence:" + fingerprint(
        {
            "baseline_configuration_sha256": (baseline_configuration_sha256),
            "registry_sha256": registry_sha256,
        }
    )

    validation_groups = defaultdict(list)

    test_groups = defaultdict(list)

    all_groups = set()

    # Include groups even if their examples
    # were missing from one evaluation partition.
    for example in split.dataset.examples:
        item = ResearchMLInput(example)

        all_groups.add(item.group)

    for example in split.validation.examples:
        item = ResearchMLInput(example)

        validation_groups[item.group].append(item)

    for example in split.test.examples:
        item = ResearchMLInput(example)

        test_groups[item.group].append(item)

    results = []

    for group in sorted(
        all_groups,
        key=repr,
    ):
        policy_key = (
            group.family,
            group.canonical_unit,
        )

        if policy_key not in policies:
            raise ValueError(
                f"Missing qualification policy for {group.family}/{group.canonical_unit}"
            )

        policy = policies[policy_key]

        group_metadata = canonical_value(asdict(group))

        scope = ForecastScope(
            dataset_id=fingerprint(
                {
                    "dataset_sha256": dataset_sha256,
                    "group": group_metadata,
                }
            ),
            split_id=split_sha256,
            zone_id=group.zone_id,
            sensor_instance_id=group.sensor_instance_id,
            family=group.family,
            unit=group.canonical_unit,
            horizon_seconds=group.horizon_seconds,
        )

        qualification = qualify_research_persistence(
            validation_examples=validation_groups.get(
                group,
                [],
            ),
            test_examples=test_groups.get(
                group,
                [],
            ),
            baseline=baseline,
            scope=scope,
            policy=policy,
            model_id=baseline_model_id,
        )

        result = qualification.summary()

        result["group"] = group_metadata

        result["policy"] = policy.model_dump(mode="json")

        result["policy_sha256"] = fingerprint(result["policy"])

        results.append(result)

    capabilities = build_sensor_capability_report(results)

    qualified_count = sum(
        result["decision"]["status"] == "RESEARCH_QUALIFIED" for result in results
    )

    return {
        "report_version": REPORT_VERSION,
        "assessment_context": "RETROSPECTIVE",
        "forecast_method": "PERSISTENCE",
        "dataset_sha256": dataset_sha256,
        "split_sha256": split_sha256,
        "registry_sha256": registry_sha256,
        "baseline_model_id": baseline_model_id,
        "baseline_configuration": (baseline_configuration),
        "baseline_configuration_sha256": (baseline_configuration_sha256),
        "total_groups": len(results),
        "qualified_groups": qualified_count,
        "unavailable_groups": (len(results) - qualified_count),
        "total_sensor_groups": len(capabilities),
        "group_results": results,
        "sensor_capabilities": capabilities,
        "production_approval": False,
    }


def run_hollin_hill_baseline_experiment(
    *,
    source: str | Path,
    policy: QualificationPolicy,
    start_time: datetime = DEFAULT_START,
    end_time: datetime = DEFAULT_END,
    origin_stride_seconds: int = 3600,
    maximum_examples: int = 100000,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
) -> Path:
    """Run a real-data persistence experiment without ML training."""

    validate_experiment_window(
        start_time,
        end_time,
    )

    if type(maximum_examples) is not int or maximum_examples <= 0:
        raise ValueError("Maximum examples must be a positive integer")

    start_time = start_time.astimezone(UTC)

    end_time = end_time.astimezone(UTC)

    replay_config = build_hollin_hill_replay_config(
        origin_stride_seconds=origin_stride_seconds,
    )

    workload = estimate_workload(
        start_time=start_time,
        end_time=end_time,
        stride_seconds=origin_stride_seconds,
        sensor_count=5,
        horizon_count=len(replay_config.candidate_horizons_seconds),
    )

    if workload["forecast_origins"] > replay_config.maximum_origins:
        raise ValueError("Experiment exceeds maximum forecast origins")

    if workload["maximum_possible_examples"] > maximum_examples:
        raise ValueError("Experiment exceeds maximum example budget")

    print(
        json.dumps(workload, indent=4),
        flush=True,
    )

    started = perf_counter()

    print(
        "Loading real historical observations...",
        flush=True,
    )

    ingestion_started = perf_counter()

    research = ingest_hollin_hill_moisture(
        source,
        replay_config=replay_config,
    )

    ingestion_seconds = perf_counter() - ingestion_started

    observations = research.ingestion.observations

    if not observations:
        raise ValueError("No historical observations found")

    earliest = min(item.observed_at for item in observations)

    latest = max(item.observed_at for item in observations)

    history_start = start_time - timedelta(seconds=replay_config.lookback_seconds)

    label_cutoff = end_time + timedelta(
        seconds=(
            max(replay_config.candidate_horizons_seconds)
            + replay_config.assumed_availability_delay_seconds
            + replay_config.target_tolerance_seconds
        )
    )

    if history_start < earliest:
        raise ValueError("Insufficient source coverage before experiment")

    if label_cutoff > latest:
        raise ValueError("Insufficient source coverage after experiment")

    print(
        "Generating historical forecasting examples...",
        flush=True,
    )

    generation_started = perf_counter()

    builder = ResearchDatasetBuilder(
        replay=research.replay,
        registry=research.registry,
        include_zone_features=False,
        include_backup_targets=False,
        maximum_examples=maximum_examples,
    )

    dataset = builder.build(
        start_time=start_time,
        end_time=end_time,
        label_cutoff=label_cutoff,
    )

    generation_seconds = perf_counter() - generation_started

    print(
        "Generated examples:",
        dataset.total_examples,
        flush=True,
    )

    split_started = perf_counter()

    split = ResearchChronologicalSplitter().split(dataset)

    split_seconds = perf_counter() - split_started

    baseline = BaselineForecaster(registry=research.registry)

    print(
        "Evaluating persistence across all groups...",
        flush=True,
    )

    evaluation_started = perf_counter()

    report = evaluate_research_baseline(
        split=split,
        baseline=baseline,
        policies={
            ("soil_moisture", "fraction"): policy,
        },
    )

    evaluation_seconds = perf_counter() - evaluation_started

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")

    experiment_id = f"hh_baseline_{timestamp}_{uuid4().hex[:8]}"

    directory = Path(output_root) / experiment_id

    directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    timings = {
        "ingestion": ingestion_seconds,
        "dataset_generation": generation_seconds,
        "chronological_split": split_seconds,
        "baseline_qualification": evaluation_seconds,
        "total": perf_counter() - started,
    }

    manifest = {
        "experiment_version": EXPERIMENT_VERSION,
        "experiment_id": experiment_id,
        "status": "COMPLETED",
        "created_at": datetime.now(UTC).isoformat(),
        "dataset_kind": "REAL_EXTERNAL_OBSERVATIONS",
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "forecast_method": "PERSISTENCE",
        "source_file_sha256": (research.ingestion.source_file_sha256),
        "start_time": start_time.isoformat(),
        "end_time_exclusive": end_time.isoformat(),
        "history_start": history_start.isoformat(),
        "label_cutoff": label_cutoff.isoformat(),
        "origin_stride_seconds": origin_stride_seconds,
        "generated_examples": dataset.total_examples,
        "maximum_examples": maximum_examples,
        "dataset_sha256": report["dataset_sha256"],
        "split_sha256": report["split_sha256"],
        "baseline_model_id": report["baseline_model_id"],
        "total_groups": report["total_groups"],
        "qualified_groups": report["qualified_groups"],
        "unavailable_groups": report["unavailable_groups"],
        "policy": policy.model_dump(mode="json"),
        "policy_sha256": fingerprint(policy.model_dump(mode="json")),
        "ml_training_executed": False,
        "rainfall_included": False,
        "tilt_included": False,
        "workload": workload,
        "timing_seconds": timings,
        "production_approval": False,
    }

    write_report(
        directory / "ingestion_summary.json",
        research.summary(),
    )

    write_report(
        directory / "dataset_summary.json",
        dataset.summary(),
    )

    write_report(
        directory / "split_summary.json",
        split.summary(),
    )

    write_report(
        directory / "baseline_qualification.json",
        report,
    )

    write_report(
        directory / "baseline_capability_report.json",
        {
            "report_version": REPORT_VERSION,
            "assessment_context": "RETROSPECTIVE",
            "split_sha256": report["split_sha256"],
            "total_sensor_groups": (report["total_sensor_groups"]),
            "total_groups": report["total_groups"],
            "qualified_groups": report["qualified_groups"],
            "unavailable_groups": (report["unavailable_groups"]),
            "sensors": report["sensor_capabilities"],
            "production_approval": False,
        },
    )

    write_report(
        directory / "qualification_policy.json",
        policy.model_dump(mode="json"),
    )

    write_report(
        directory / "timing_summary.json",
        timings,
    )

    write_report(
        directory / "experiment_manifest.json",
        manifest,
    )

    print(
        json.dumps(
            manifest,
            indent=4,
            allow_nan=False,
        ),
        flush=True,
    )

    return directory


def main() -> None:
    """Command-line persistence experiment."""

    parser = argparse.ArgumentParser(
        description=("GeoNex C3 independent real-data persistence experiment"),
    )

    parser.add_argument(
        "--csv",
        default=DEFAULT_SOURCE,
    )

    parser.add_argument(
        "--start",
        type=parse_utc_datetime,
        default=DEFAULT_START,
    )

    parser.add_argument(
        "--end",
        type=parse_utc_datetime,
        default=DEFAULT_END,
    )

    parser.add_argument(
        "--stride",
        type=int,
        default=3600,
    )

    parser.add_argument(
        "--maximum-examples",
        type=int,
        default=100000,
    )

    parser.add_argument(
        "--output-root",
        default=DEFAULT_OUTPUT_ROOT,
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
        "--maximum-rmse",
        type=float,
        required=True,
    )

    args = parser.parse_args()

    policy = QualificationPolicy(
        policy_version=args.policy_version,
        minimum_examples=args.minimum_examples,
        minimum_coverage=args.minimum_coverage,
        maximum_mae=args.maximum_mae,
        maximum_rmse=args.maximum_rmse,
        minimum_improvement_percent=5.0,
    )

    directory = run_hollin_hill_baseline_experiment(
        source=args.csv,
        policy=policy,
        start_time=args.start,
        end_time=args.end,
        origin_stride_seconds=args.stride,
        maximum_examples=args.maximum_examples,
        output_root=args.output_root,
    )

    print(
        "Baseline experiment reports saved:",
        directory,
    )


if __name__ == "__main__":
    main()
