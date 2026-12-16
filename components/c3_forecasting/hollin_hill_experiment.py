"""Real historical soil moisture ML experiments for GeoNex C3."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.hollin_hill_ingestion import (
    build_hollin_hill_replay_config,
    ingest_hollin_hill_moisture,
)
from components.c3_forecasting.ml_forecasting import (
    MLForecaster,
)
from components.c3_forecasting.research_dataset import (
    ResearchTrainingDataset,
)
from components.c3_forecasting.research_dataset_builder import (
    ResearchDatasetBuilder,
)
from components.c3_forecasting.research_experiment import (
    train_bound_experiment,
)
from components.c3_forecasting.research_horizon_report import (
    build_research_horizon_report,
)
from components.c3_forecasting.research_ml_training import (
    ResearchMLTrainingManager,
)
from components.c3_forecasting.research_splitter import (
    ResearchChronologicalSplitter,
)
from components.c3_forecasting.research_test_evaluator import (
    ResearchIndependentEvaluator,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

EXPERIMENT_VERSION = "1.0.0"

DEFAULT_SOURCE = "data/external/hollin_hill/extracted/data/moisture/Moisture_20cm_all_locations.csv"

DEFAULT_OUTPUT_ROOT = "experiments/c3/research_runs"

DEFAULT_START = datetime(2021, 6, 1, tzinfo=UTC)

DEFAULT_END = datetime(2021, 7, 1, tzinfo=UTC)


def validate_experiment_window(
    start_time: datetime,
    end_time: datetime,
) -> None:
    """Require valid timezone-aware chronological boundaries."""

    for value in (start_time, end_time):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Experiment timestamps must be timezone-aware")

    if start_time >= end_time:
        raise ValueError("Experiment start must precede end")


def estimate_workload(
    *,
    start_time: datetime,
    end_time: datetime,
    stride_seconds: int,
    sensor_count: int,
    horizon_count: int,
) -> dict:
    """Calculate a conservative maximum example count."""

    validate_experiment_window(
        start_time,
        end_time,
    )

    for value in (
        stride_seconds,
        sensor_count,
        horizon_count,
    ):
        if type(value) is not int or value <= 0:
            raise ValueError("Workload parameters must be positive integers")

    start_utc = start_time.astimezone(UTC)

    end_utc = end_time.astimezone(UTC)

    duration = end_utc - start_utc

    stride = timedelta(seconds=stride_seconds)

    origins, remainder = divmod(
        duration,
        stride,
    )

    if remainder:
        origins += 1

    maximum_examples = origins * sensor_count * horizon_count

    return {
        "forecast_origins": origins,
        "sensor_count": sensor_count,
        "horizon_count": horizon_count,
        "potential_model_groups": (sensor_count * horizon_count),
        "maximum_possible_examples": (maximum_examples),
    }


def write_report(
    path: Path,
    content: dict,
) -> None:
    """Save a compact JSON experiment report."""

    path.write_text(
        json.dumps(
            content,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def evaluate_research_dataset(
    dataset: ResearchTrainingDataset,
    registry: SensorRegistry,
) -> dict:
    """Train and evaluate an already prepared research dataset."""

    split_started = perf_counter()

    splitter = ResearchChronologicalSplitter()

    split = splitter.split(dataset)

    split_seconds = perf_counter() - split_started

    forecaster = MLForecaster(registry=registry)

    baseline = BaselineForecaster(registry=registry)

    manager = ResearchMLTrainingManager(
        forecaster=forecaster,
        baseline=baseline,
    )

    print(
        "Training ML candidates...",
        flush=True,
    )

    training_started = perf_counter()

    experiment = train_bound_experiment(
        manager,
        split,
    )

    training_seconds = perf_counter() - training_started

    print(
        "Evaluating selected candidates...",
        flush=True,
    )

    evaluation_started = perf_counter()

    evaluator = ResearchIndependentEvaluator(
        forecaster=forecaster,
        baseline=baseline,
    )

    evaluation = evaluator.evaluate(
        experiment,
        split,
    )

    horizon_report = build_research_horizon_report(evaluation)

    evaluation_seconds = perf_counter() - evaluation_started

    return {
        "split_summary": split.summary(),
        "training_summary": (experiment.training_result.summary()),
        "experiment_identity": (experiment.summary()),
        "independent_evaluation": (evaluation.summary()),
        "horizon_report": horizon_report,
        "ml_configuration": (forecaster.config.model_dump(mode="json")),
        "baseline_configuration": (baseline.config.model_dump(mode="json")),
        "timing_seconds": {
            "chronological_split": split_seconds,
            "model_training": training_seconds,
            "independent_evaluation": (evaluation_seconds),
        },
        "production_approval": False,
    }


def run_hollin_hill_experiment(
    *,
    source: str | Path,
    start_time: datetime = DEFAULT_START,
    end_time: datetime = DEFAULT_END,
    origin_stride_seconds: int = 3600,
    maximum_examples: int = 100000,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
) -> Path:
    """Run a bounded real historical research experiment."""

    validate_experiment_window(
        start_time,
        end_time,
    )

    if type(maximum_examples) is not int or maximum_examples <= 0:
        raise ValueError("Maximum examples must be a positive integer")

    start_time = start_time.astimezone(UTC)

    end_time = end_time.astimezone(UTC)

    replay_config = build_hollin_hill_replay_config(
        origin_stride_seconds=(origin_stride_seconds),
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
        raise ValueError(
            "Experiment exceeds maximum example budget. "
            "Reduce the historical period or increase "
            "the forecast origin stride."
        )

    print(
        json.dumps(
            workload,
            indent=4,
        ),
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
        raise ValueError("Insufficient source coverage before experiment start")

    if label_cutoff > latest:
        raise ValueError("Insufficient source coverage after experiment end")

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")

    experiment_id = f"hh_moisture_{timestamp}_{uuid4().hex[:8]}"

    directory = Path(output_root) / experiment_id

    directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    manifest = {
        "experiment_version": EXPERIMENT_VERSION,
        "experiment_id": experiment_id,
        "status": "RUNNING",
        "created_at": (datetime.now(UTC).isoformat()),
        "dataset_kind": ("REAL_EXTERNAL_OBSERVATIONS"),
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "source_file_sha256": (research.ingestion.source_file_sha256),
        "start_time": start_time.isoformat(),
        "end_time_exclusive": end_time.isoformat(),
        "history_start": history_start.isoformat(),
        "label_cutoff": label_cutoff.isoformat(),
        "origin_stride_seconds": (origin_stride_seconds),
        "maximum_examples": maximum_examples,
        "workload": workload,
        "cross_location_features_enabled": False,
        "rainfall_included": False,
        "tilt_included": False,
        "model_artifacts_saved": False,
        "production_approval": False,
    }

    manifest_path = directory / "experiment_manifest.json"

    write_report(
        manifest_path,
        manifest,
    )

    try:
        write_report(
            directory / "ingestion_summary.json",
            research.summary(),
        )

        print(
            "Generating historical training examples...",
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

        write_report(
            directory / "dataset_summary.json",
            dataset.summary(),
        )

        print(
            "Generated examples:",
            dataset.total_examples,
            flush=True,
        )

        result = evaluate_research_dataset(
            dataset,
            research.registry,
        )

        for name in (
            "split_summary",
            "training_summary",
            "experiment_identity",
            "independent_evaluation",
            "horizon_report",
            "ml_configuration",
            "baseline_configuration",
        ):
            write_report(
                directory / f"{name}.json",
                result[name],
            )

        timings = {
            "ingestion": ingestion_seconds,
            "dataset_generation": (generation_seconds),
            **result["timing_seconds"],
            "total": perf_counter() - started,
        }

        write_report(
            directory / "timing_summary.json",
            timings,
        )

        manifest["status"] = "COMPLETED"

        manifest["completed_at"] = datetime.now(UTC).isoformat()

        manifest["generated_examples"] = dataset.total_examples

        manifest["split_sha256"] = result["experiment_identity"]["split_sha256"]

        manifest["trained_models"] = result["training_summary"]["trained_models"]

        manifest["selected_models"] = result["training_summary"]["selected_models"]

        manifest["evaluated_models"] = result["independent_evaluation"]["evaluated_models"]

        manifest["passed_models"] = result["independent_evaluation"]["passed_models"]

        manifest["timing_seconds"] = timings

        write_report(
            manifest_path,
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

    except Exception as error:
        manifest["status"] = "FAILED"

        manifest["error_type"] = type(error).__name__

        manifest["error_message"] = str(error)

        write_report(
            manifest_path,
            manifest,
        )

        raise


def parse_utc_datetime(value: str) -> datetime:

    result = datetime.fromisoformat(value)

    if result.utcoffset() is None:
        raise ValueError("Specify an explicit timezone offset")

    return result.astimezone(UTC)


def main() -> None:

    parser = argparse.ArgumentParser(description=("GeoNex C3 real historical ML experiment"))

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

    args = parser.parse_args()

    directory = run_hollin_hill_experiment(
        source=args.csv,
        start_time=args.start,
        end_time=args.end,
        origin_stride_seconds=args.stride,
        maximum_examples=args.maximum_examples,
        output_root=args.output_root,
    )

    print(
        "Experiment reports saved:",
        directory,
    )


if __name__ == "__main__":
    main()
