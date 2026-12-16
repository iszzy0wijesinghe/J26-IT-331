
"""Run a synthetic C3 forecasting research experiment."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.dataset_exporter import (
    DatasetExporter,
    sha256_file,
    write_json,
)
from components.c3_forecasting.dataset_splitter import (
    ChronologicalDatasetSplitter,
)
from components.c3_forecasting.ml_demo_data import (
    generate_demo_dataset,
)
from components.c3_forecasting.ml_forecasting import (
    MLForecaster,
)
from components.c3_forecasting.ml_test_evaluator import (
    MLIndependentTestEvaluator,
)
from components.c3_forecasting.ml_training_manager import (
    MLTrainingManager,
)
from components.c3_forecasting.model_artifacts import (
    ModelArtifactStore,
    runtime_versions,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)


def run_demo_experiment(
    *,
    output_root: str | Path,
    number_of_origins: int = 600,
    random_seed: int = 42,
) -> Path:
    """Execute a complete synthetic-only experiment."""

    experiment_id = datetime.now(UTC).strftime(
        "c3_demo_%Y%m%d_%H%M%S_%f"
    )

    output_directory = (
        Path(output_root) / experiment_id
    )

    output_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    dataset = generate_demo_dataset(
        number_of_origins=number_of_origins,
        random_seed=random_seed,
    )

    splitter = ChronologicalDatasetSplitter()

    split = splitter.split(dataset)

    registry = SensorRegistry()

    forecaster = MLForecaster(
        registry=registry
    )

    baseline = BaselineForecaster(
        registry=registry
    )

    manager = MLTrainingManager(
        forecaster=forecaster,
        baseline=baseline,
    )

    evaluator = MLIndependentTestEvaluator(
        forecaster=forecaster,
        baseline=baseline,
    )

    dataset_manifest = DatasetExporter().export(
        split,
        output_directory / "dataset",
        data_purpose="DEVELOPMENT_TEST",
    )

    training_result = manager.train(split)

    validation_summary = training_result.summary()

    test_result = evaluator.evaluate(
        training_result,
        split,
    )

    test_summary = test_result.summary()

    write_json(
        output_directory / "dataset_summary.json",
        dataset.summary(),
    )

    write_json(
        output_directory / "split_summary.json",
        split.summary(),
    )

    write_json(
        output_directory / "validation_results.json",
        validation_summary,
    )

    write_json(
        output_directory / "test_results.json",
        test_summary,
    )

    store = ModelArtifactStore(
        output_directory / "models"
    )

    artifacts = []

    test_index = {
        evaluation.group: evaluation
        for evaluation in test_result.evaluations
    }

    for group_result in training_result.groups:

        selected = group_result.selected_candidate

        if selected is None:
            continue

        test_evaluation = test_index.get(
            group_result.group
        )

        if test_evaluation is None:
            continue

        if not test_evaluation.passed_research_gate:
            continue

        candidate_summary = {
            "model_name": (
                selected.model.model_name
            ),

            "mae": selected.metrics.mae,

            "rmse": selected.metrics.rmse,

            "coverage": selected.metrics.coverage,

            "improvement_percent": (
                selected.improvement_percent
            ),

            "eligible_for_selection": (
                selected.eligible_for_selection
            ),

            "dataset_manifest_sha256": (
                sha256_file(dataset_manifest)
            ),
        }

        reference = store.save(
            selected.model,
            experiment_id=experiment_id,
            data_purpose="DEVELOPMENT_TEST",
            validation_summary=candidate_summary,
            test_summary=test_evaluation.summary(),
        )

        # Verify a trusted artifact immediately after
        # saving it and check prediction consistency.

        restored = store.load(
            reference.artifact_id,
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
            registry=registry,
            trusted_source=True,
        )

        matching_examples = [
            example
            for example in split.test.examples
            if (
                example.zone_id
                == restored.group.zone_id
                and example.sensor_instance_id
                == restored.group.sensor_instance_id
                and example.horizon_seconds
                == restored.group.horizon_seconds
            )
        ]

        example = matching_examples[0]

        original_prediction = forecaster.predict(
            selected.model,
            features=example.features,
            group=selected.model.group,
        )

        restored_prediction = forecaster.predict(
            restored,
            features=example.features,
            group=restored.group,
        )

        if original_prediction != restored_prediction:
            raise RuntimeError(
                "Restored model prediction differs"
            )

        artifacts.append(
            {
                "artifact_id": reference.artifact_id,

                "model_name": restored.model_name,

                "directory": str(
                    reference.directory.relative_to(
                        output_directory
                    )
                ),

                "manifest_sha256": (
                    reference.manifest_sha256
                ),

                "model_sha256": (
                    reference.model_sha256
                ),

                "restore_verified": True,

                "production_approval": False,
            }
        )

    report = {
        "experiment_id": experiment_id,

        "data_purpose": "DEVELOPMENT_TEST",

        "source_origin": "SYNTHETIC",

        "random_seed": random_seed,

        "dataset_examples": (
            dataset.total_examples
        ),

        "trained_models": (
            training_result.trained_models
        ),

        "validation_selected_models": (
            training_result.selected_models
        ),

        "independently_evaluated_models": (
            test_result.evaluated_models
        ),

        "passed_test_models": (
            test_result.passed_models
        ),

        "saved_models": len(artifacts),

        "runtime_versions": runtime_versions(),

        "ml_config": (
            forecaster.config.model_dump(
                mode="json"
            )
        ),

        "split_config": (
            splitter.config.model_dump(
                mode="json"
            )
        ),

        "sensor_registry": (
            registry.config.model_dump(
                mode="json"
            )
        ),

        "dataset_manifest_sha256": (
            sha256_file(dataset_manifest)
        ),

        "artifacts": artifacts,

        "production_approval": False,
    }

    report_path = (
        output_directory
        / "experiment_report.json"
    )

    write_json(
        report_path,
        report,
    )

    return report_path


def main() -> None:
    """Run the development experiment from the CLI."""

    parser = argparse.ArgumentParser(
        description=(
            "GeoNex C3 synthetic research experiment"
        )
    )

    parser.add_argument(
        "--output-root",
        default="experiments/c3/ml_runs",
    )

    parser.add_argument(
        "--origins",
        type=int,
        default=600,
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=42,
    )

    arguments = parser.parse_args()

    report_path = run_demo_experiment(
        output_root=arguments.output_root,
        number_of_origins=arguments.origins,
        random_seed=arguments.seed,
    )

    print(
        json.dumps(
            json.loads(
                report_path.read_text(
                    encoding="utf-8"
                )
            ),
            indent=4,
        )
    )

    print(
        "\nExperiment report:",
        report_path,
    )


if __name__ == "__main__":
    main()
