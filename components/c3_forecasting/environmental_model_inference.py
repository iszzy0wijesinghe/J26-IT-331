"""Direct frozen-model inference for GeoNex C3 research forecasting."""

import argparse
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import sklearn

from components.c3_forecasting.adaptive_environmental_thresholds import (
    finite_number,
    parse_timestamp,
    validate_physical_value,
)
from components.c3_forecasting.environmental_champion_selection import (
    verify_selected_artifact,
)
from components.c3_forecasting.environmental_forecast_timeline import (
    build_timeline_point,
    forecast_key,
    index_capability,
    index_reference_profiles,
    index_uncertainty,
    read_report,
    sensor_key,
    validate_research_context,
)
from components.c3_forecasting.environmental_horizon_capability import (
    PASSED,
    file_sha256,
    normalize_horizons,
    validate_test_report,
)
from components.c3_forecasting.environmental_uncertainty_calibration import (
    read_jsonl,
)

INFERENCE_VERSION = "environmental-model-inference-1.0.0"

SUPPORTED_ML_MODELS = {
    "ridge",
    "random_forest",
    "hist_gradient_boosting",
    "residual_ridge",
    "residual_random_forest",
    "residual_hist_gradient_boosting",
}


def verify_checksum(
    path: str | Path,
    expected: str,
    name: str,
) -> str:
    """Verify an artifact against its recorded research identity."""

    actual = file_sha256(path)

    if not isinstance(expected, str):
        raise ValueError(f"Missing {name} checksum")

    if actual != expected.lower():
        raise ValueError(f"{name} checksum mismatch")

    return actual


def validate_feature_vector(
    feature_names,
    feature_values,
) -> np.ndarray:
    """Validate the ordered feature vector without using targets."""

    names = tuple(feature_names)

    values = tuple(feature_values)

    if not names:
        raise ValueError("Empty feature schema")

    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError("Invalid feature name")

    if len(set(names)) != len(names):
        raise ValueError("Duplicate feature names")

    if len(values) != len(names):
        raise ValueError("Feature vector length mismatch")

    cleaned = []

    for value in values:
        if value is None:
            cleaned.append(np.nan)

        elif isinstance(value, (bool, np.bool_)):
            cleaned.append(float(value))

        elif isinstance(
            value,
            (
                int,
                float,
                np.integer,
                np.floating,
            ),
        ):
            number = float(value)

            if np.isinf(number):
                raise ValueError("Infinite forecast feature")

            cleaned.append(number)

        else:
            raise ValueError("Invalid numeric forecast feature")

    matrix = np.asarray(
        [cleaned],
        dtype=np.float64,
    )

    if np.isnan(matrix).all():
        raise ValueError("All forecast features are unavailable")

    return matrix


def persistence_value(
    *,
    group: dict[str, Any],
    feature_names,
    feature_vector,
) -> float | None:
    """Recover the latest usable measurement for a sensor."""

    values = np.asarray(
        feature_vector,
        dtype=np.float64,
    )

    if values.shape != (
        1,
        len(feature_names),
    ):
        raise ValueError("Invalid persistence feature dimensions")

    lookup = {name: index for index, name in enumerate(feature_names)}

    prefix = f"sensor::{group['zone_id']}::{group['sensor_instance_id']}::"

    usable_key = prefix + "current_usable"

    value_key = prefix + "latest_value"

    if usable_key not in lookup or value_key not in lookup:
        raise ValueError("Missing sensor persistence features")

    usable = values[
        0,
        lookup[usable_key],
    ]

    if not np.isfinite(usable):
        return None

    if usable not in (0.0, 1.0):
        raise ValueError("Invalid sensor usability indicator")

    if usable != 1.0:
        return None

    latest = values[
        0,
        lookup[value_key],
    ]

    if not np.isfinite(latest):
        return None

    result = float(latest)

    validate_physical_value(
        family=group["family"],
        unit=group["canonical_unit"],
        value=result,
    )

    return result


def predict_selected_value(
    *,
    selection: dict[str, Any],
    feature_vector: np.ndarray,
    persistence: float | None,
    pipeline=None,
) -> float | None:
    """Execute the exact frozen forecasting strategy."""

    strategy = selection.get("selected_strategy")

    model = selection.get("selected_model")

    if selection.get("selection_status") != "PROVISIONAL_SELECTED":
        return None

    matrix = np.asarray(
        feature_vector,
        dtype=np.float64,
    )

    if matrix.ndim != 2 or matrix.shape[0] != 1:
        raise ValueError("Expected one forecast feature row")

    if np.isinf(matrix).any():
        raise ValueError("Infinite inference features")

    if strategy == "BASELINE":
        if model == "persistence":
            if persistence is None:
                return None

            return finite_number(
                persistence,
                "Persistence prediction",
            )

        if model == "training_median":
            return finite_number(
                selection["training_target_median"],
                "Frozen training median",
            )

        raise ValueError("Unsupported baseline forecasting model")

    if strategy != "ML":
        raise ValueError("Unsupported forecasting strategy")

    if model not in SUPPORTED_ML_MODELS:
        raise ValueError("Unsupported ML forecasting model")

    residual_model = model.startswith("residual_")

    if residual_model and persistence is None:
        return None

    if pipeline is None:
        raise ValueError("Selected ML pipeline is required")

    expected_features = getattr(
        pipeline,
        "n_features_in_",
        None,
    )

    if expected_features is not None and expected_features != matrix.shape[1]:
        raise ValueError("Model feature count mismatch")

    estimates = np.asarray(
        pipeline.predict(matrix),
        dtype=np.float64,
    )

    if estimates.shape != (1,):
        raise ValueError("Invalid model prediction dimensions")

    prediction = float(estimates[0])

    if residual_model:
        prediction += finite_number(
            persistence,
            "Residual persistence value",
        )

    return finite_number(
        prediction,
        "Model prediction",
    )


def extract_fitted_pipeline(
    artifact: Any,
):
    """Extract a fitted estimator from a trusted model artifact."""

    # Support artifacts containing a standalone fitted pipeline.
    if callable(getattr(artifact, "predict", None)):
        return artifact

    if not isinstance(artifact, dict):
        raise ValueError("Unsupported model artifact structure")

    # Prefer the explicitly named pipeline when present.
    if "pipeline" in artifact:
        pipeline = artifact["pipeline"]

        if not callable(getattr(pipeline, "predict", None)):
            raise ValueError("Stored pipeline does not support prediction")

        return pipeline

    # Support older wrapped artifacts only when the fitted
    # estimator can be identified unambiguously.
    candidates = [value for value in artifact.values() if callable(getattr(value, "predict", None))]

    if not candidates:
        raise ValueError("No fitted pipeline found in model artifact")

    if len(candidates) != 1:
        raise ValueError("Multiple prediction pipelines found in model artifact")

    return candidates[0]


def load_selected_pipeline(
    selection: dict[str, Any],
    *,
    experiment_directory: str | Path,
    trust_local_model_artifacts: bool,
):
    """Load and extract a verified local fitted model pipeline."""

    if selection.get("selected_strategy") != "ML":
        raise ValueError("Expected selected ML model")

    if trust_local_model_artifacts is not True:
        raise PermissionError("Explicit local model artifact trust is required")

    directory = Path(experiment_directory).resolve()

    verify_selected_artifact(
        selection,
        experiment_directory=directory,
    )

    artifact_path = (directory / selection["selected_artifact_path"]).resolve()

    artifact = joblib.load(artifact_path)

    pipeline = extract_fitted_pipeline(artifact)

    return pipeline


def index_selected_models(
    selection_report: dict[str, Any],
    capability_index: dict,
) -> dict:
    """Match frozen selection identities to the research screen."""

    index = {}

    for selection in selection_report["groups"]:
        key = forecast_key(selection)

        if key in index:
            raise ValueError("Duplicate selected model group")

        if key not in capability_index:
            raise ValueError("Selected model has no capability group")

        capability = capability_index[key]

        for field in (
            "family",
            "canonical_unit",
            "selected_strategy",
            "selected_model",
        ):
            if selection.get(field) != capability.get(field):
                raise ValueError(f"Frozen selection identity mismatch: {field}")

        if capability["test_status"] == PASSED:
            if selection.get("selection_status") != "PROVISIONAL_SELECTED":
                raise ValueError("Passed group has no frozen selected model")

        index[key] = selection

    if set(index) != set(capability_index):
        raise ValueError("Incomplete frozen model selection")

    return index


def load_feature_snapshot(
    *,
    dataset_directory: str | Path,
    split_manifest: dict[str, Any],
    forecast_origin,
) -> dict[str, Any]:
    """Read exactly one feature snapshot from the verified dataset."""

    directory = Path(dataset_directory)

    manifest_path = directory / "dataset_manifest.json"

    manifest_hash = verify_checksum(
        manifest_path,
        split_manifest["feature_manifest_sha256"],
        "Feature manifest",
    )

    manifest = read_report(manifest_path)

    if manifest.get("dataset_version") != ("environmental-dataset-1.0.0"):
        raise ValueError("Unsupported feature dataset version")

    if manifest.get("status") != "COMPLETED":
        raise ValueError("Feature dataset is incomplete")

    if manifest.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research features are supported")

    if manifest.get("future_targets_included") is not False:
        raise ValueError("Forecast features contain future targets")

    if manifest.get("production_approval") is not False:
        raise ValueError("Unexpected operational feature approval")

    if manifest.get("dataset_sha256") != (split_manifest["parent_dataset_sha256"]):
        raise ValueError("Feature parent dataset identity mismatch")

    if manifest.get("feature_file") != ("feature_rows.jsonl.gz"):
        raise ValueError("Unexpected feature filename")

    feature_path = directory / manifest["feature_file"]

    feature_hash = verify_checksum(
        feature_path,
        split_manifest["parent_feature_file_sha256"],
        "Feature file",
    )

    feature_names = tuple(manifest["feature_schema"])

    if len(feature_names) != manifest["feature_count"]:
        raise ValueError("Feature schema count mismatch")

    origin = parse_timestamp(forecast_origin)

    found = None

    for row in read_jsonl(feature_path):
        row_origin = parse_timestamp(row["forecast_origin"])

        if row_origin != origin:
            continue

        if found is not None:
            raise ValueError("Duplicate feature snapshot origin")

        if row["group_id"] != manifest["group_id"]:
            raise ValueError("Feature research group mismatch")

        if parse_timestamp(row["history_start"]) > origin:
            raise ValueError("Invalid feature history boundary")

        found = row

    if found is None:
        raise ValueError("No feature snapshot at requested origin")

    feature_vector = validate_feature_vector(
        feature_names,
        found["feature_values"],
    )

    return {
        "source_id": manifest["group_id"],
        "row_id": found["row_id"],
        "forecast_origin": origin.isoformat(),
        "feature_names": feature_names,
        "feature_vector": feature_vector,
        "feature_count": len(feature_names),
        "usable_sensor_count": found["usable_sensor_count"],
        "sensor_count": found["sensor_count"],
        "feature_manifest_sha256": manifest_hash,
        "feature_file_sha256": feature_hash,
    }


def generate_model_predictions(
    *,
    capability: dict[str, Any],
    selection_report: dict[str, Any],
    snapshot: dict[str, Any],
    experiment_directory: str | Path,
    requested_horizons: list[int],
    trust_local_model_artifacts: bool,
    pipeline_loader=load_selected_pipeline,
) -> tuple[dict, dict]:
    """Execute available research-screened forecasting models."""

    capability_index = index_capability(capability)

    selected_index = index_selected_models(
        selection_report,
        capability_index,
    )

    requested = set(normalize_horizons(requested_horizons))

    predictions = {}

    provenance = {}

    persistence_cache = {}

    for key, group in sorted(capability_index.items()):
        if group["horizon_seconds"] not in requested:
            continue

        if group["test_status"] != PASSED:
            continue

        selection = selected_index[key]

        sensor = sensor_key(group)

        if sensor not in persistence_cache:
            persistence_cache[sensor] = persistence_value(
                group=group,
                feature_names=snapshot["feature_names"],
                feature_vector=snapshot["feature_vector"],
            )

        persistence = persistence_cache[sensor]

        model = selection["selected_model"]

        pipeline = None

        needs_pipeline = selection["selected_strategy"] == "ML" and (
            not model.startswith("residual_") or persistence is not None
        )

        if needs_pipeline:
            pipeline = pipeline_loader(
                selection,
                experiment_directory=(experiment_directory),
                trust_local_model_artifacts=(trust_local_model_artifacts),
            )

        prediction = predict_selected_value(
            selection=selection,
            feature_vector=snapshot["feature_vector"],
            persistence=persistence,
            pipeline=pipeline,
        )

        predictions[key] = prediction

        provenance[key] = {
            "persistence_value": persistence,
            "persistence_available": (persistence is not None),
            "model_artifact_sha256": selection.get("selected_artifact_sha256"),
            "uses_training_median": (model == "training_median"),
            "model_artifact_loaded": (pipeline is not None),
            "feature_row_id": snapshot["row_id"],
        }

    return predictions, provenance


def compose_direct_timeline(
    *,
    capability: dict[str, Any],
    threshold_report: dict[str, Any],
    uncertainty_report: dict[str, Any],
    snapshot: dict[str, Any],
    predictions: dict,
    provenance: dict,
    requested_horizons: list[int],
    maximum_reference_age_days: int = 7,
) -> dict[str, Any]:
    """Compose new model outputs into future-target slots."""

    validate_research_context(
        capability,
        threshold_report,
        uncertainty_report,
    )

    if type(maximum_reference_age_days) is not int or maximum_reference_age_days <= 0:
        raise ValueError("Maximum reference age must be positive")

    if snapshot["source_id"] != threshold_report["source_id"]:
        raise ValueError("Feature and threshold source mismatch")

    origin = parse_timestamp(snapshot["forecast_origin"])

    horizons = normalize_horizons(requested_horizons)

    capability_index = index_capability(capability)

    reference_index = index_reference_profiles(threshold_report)

    uncertainty_index = index_uncertainty(uncertainty_report)

    timeline = []

    all_points = []

    for horizon in horizons:
        points = []

        for sensor in capability["sensors"]:
            key = (
                *sensor_key(sensor),
                horizon,
            )

            point = build_timeline_point(
                sensor=sensor,
                horizon_seconds=horizon,
                forecast_origin=origin,
                capability_group=(capability_index.get(key)),
                predictions=predictions,
                profile=reference_index.get(sensor_key(sensor)),
                calibration_group=(uncertainty_index.get(key)),
                calibration_as_of=uncertainty_report["as_of"],
                maximum_reference_age_days=(maximum_reference_age_days),
            )

            if point["forecast_available"]:
                point["forecast_status"] = "DIRECT_RESEARCH_PREDICTION"

            elif point["forecast_status"] == ("NO_ARCHIVED_PREDICTION"):
                point["forecast_status"] = "NO_DIRECT_PREDICTION"

            point["prediction_source"] = "FROZEN_MODEL_INFERENCE"

            point["inference_provenance"] = provenance.get(key)

            points.append(point)

            all_points.append(point)

        available = sum(point["forecast_available"] for point in points)

        timeline.append(
            {
                "target_at": (origin + timedelta(seconds=horizon)).isoformat(),
                "horizon_seconds": horizon,
                "horizon_hours": horizon / 3600,
                "expected_sensors": len(points),
                "available_predictions": available,
                "unavailable_predictions": (len(points) - available),
                "landslide_risk_status": "NOT_VALIDATED",
                "sensors": points,
            }
        )

    available_count = sum(point["forecast_available"] for point in all_points)

    return {
        "inference_version": INFERENCE_VERSION,
        "data_purpose": "RESEARCH",
        "assessment_context": ("RETROSPECTIVE_DIRECT_INFERENCE_POST_TEST_SCREEN"),
        "source_id": snapshot["source_id"],
        "parent_dataset_sha256": capability["parent_dataset_sha256"],
        "selection_report_sha256": capability["selection_report_sha256"],
        "forecast_origin": origin.isoformat(),
        "feature_row_id": snapshot["row_id"],
        "feature_count": snapshot["feature_count"],
        "usable_input_sensors": snapshot["usable_sensor_count"],
        "requested_horizons_seconds": horizons,
        "sensor_count": len(capability["sensors"]),
        "timeline_target_count": len(timeline),
        "total_forecast_points": len(all_points),
        "available_forecast_points": available_count,
        "unavailable_forecast_points": (len(all_points) - available_count),
        "available_reference_classifications": sum(
            point["reference_classification"] is not None for point in all_points
        ),
        "available_intervals": sum(point["interval_available"] for point in all_points),
        "forecast_status_counts": dict(Counter(point["forecast_status"] for point in all_points)),
        "new_forecasts_generated": available_count > 0,
        "archived_predictions_used": False,
        "actual_target_values_used": False,
        "models_retrained": False,
        "capability_screen_applied_post_test": True,
        "prospective_forecast": False,
        "landslide_prediction_validated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "timeline": timeline,
    }


def main() -> None:
    """Execute frozen models from verified research feature snapshots."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 direct champion inference"))

    for argument in (
        "--dataset-directory",
        "--split-directory",
        "--experiment-directory",
        "--selection-report",
        "--capability-report",
        "--threshold-report",
        "--uncertainty-report",
        "--test-report",
        "--output",
    ):
        parser.add_argument(
            argument,
            type=Path,
            required=True,
        )

    parser.add_argument(
        "--selection-sha256",
        required=True,
    )

    parser.add_argument(
        "--test-report-sha256",
        required=True,
    )

    parser.add_argument(
        "--forecast-origin",
        required=True,
    )

    parser.add_argument(
        "--horizons",
        nargs="+",
        type=int,
    )

    parser.add_argument(
        "--maximum-reference-age-days",
        type=int,
        default=7,
    )

    parser.add_argument(
        "--trust-local-model-artifacts",
        action="store_true",
    )

    args = parser.parse_args()

    selection_hash = verify_checksum(
        args.selection_report,
        args.selection_sha256,
        "Frozen selection",
    )

    selection = read_report(args.selection_report)

    if selection.get("selection_version") != ("environmental-champion-selection-1.0.0"):
        raise ValueError("Unsupported frozen selection version")

    if (
        selection.get("status") != "COMPLETED"
        or selection.get("data_purpose") != "RESEARCH"
        or selection.get("production_approval") is not False
    ):
        raise ValueError("Invalid research model selection")

    test_hash = verify_checksum(
        args.test_report,
        args.test_report_sha256,
        "Independent test report",
    )

    test_report = read_report(args.test_report)

    validate_test_report(test_report)

    capability = read_report(args.capability_report)

    thresholds = read_report(args.threshold_report)

    uncertainty = read_report(args.uncertainty_report)

    validate_research_context(
        capability,
        thresholds,
        uncertainty,
    )

    if (
        capability["selection_report_sha256"] != selection_hash
        or test_report["selection_report_sha256"] != selection_hash
    ):
        raise ValueError("Frozen selection evidence mismatch")

    if capability["source_test_report_sha256"] != test_hash:
        raise ValueError("Capability test report identity mismatch")

    if uncertainty.get("source_capability_sha256") != file_sha256(args.capability_report):
        raise ValueError("Capability artifact checksum mismatch")

    split_manifest_path = args.split_directory / "split_manifest.json"

    split_hash = verify_checksum(
        split_manifest_path,
        selection["split_manifest_sha256"],
        "Dataset split manifest",
    )

    split_manifest = read_report(split_manifest_path)

    if (
        test_report["split_manifest_sha256"] != split_hash
        or thresholds["split_manifest_sha256"] != split_hash
    ):
        raise ValueError("Research split identity mismatch")

    parent_hash = split_manifest["parent_dataset_sha256"]

    if any(
        report.get("parent_dataset_sha256") != parent_hash
        for report in (
            selection,
            capability,
            thresholds,
            test_report,
        )
    ):
        raise ValueError("Research parent dataset identity mismatch")

    ml_report_path = args.experiment_directory / "environmental_ml_report.json"

    ml_report_hash = verify_checksum(
        ml_report_path,
        selection["ml_report_sha256"],
        "ML experiment report",
    )

    if test_report["ml_report_sha256"] != (ml_report_hash):
        raise ValueError("Independent test ML report mismatch")

    ml_report = read_report(ml_report_path)

    if sklearn.__version__ != ml_report["scikit_learn_version"]:
        raise ValueError("Installed scikit-learn version differs from training")

    origin = parse_timestamp(args.forecast_origin)

    test_start = parse_timestamp(split_manifest["boundaries"]["test_start"])

    if origin < test_start:
        raise ValueError("Origin precedes the frozen selection evaluation period")

    snapshot = load_feature_snapshot(
        dataset_directory=args.dataset_directory,
        split_manifest=split_manifest,
        forecast_origin=origin,
    )

    if snapshot["feature_count"] != ml_report["feature_count"]:
        raise ValueError("Training and inference feature counts differ")

    horizons = normalize_horizons(
        args.horizons if args.horizons is not None else capability["planned_horizons_seconds"]
    )

    predictions, provenance = generate_model_predictions(
        capability=capability,
        selection_report=selection,
        snapshot=snapshot,
        experiment_directory=args.experiment_directory,
        requested_horizons=horizons,
        trust_local_model_artifacts=(args.trust_local_model_artifacts),
    )

    report = compose_direct_timeline(
        capability=capability,
        threshold_report=thresholds,
        uncertainty_report=uncertainty,
        snapshot=snapshot,
        predictions=predictions,
        provenance=provenance,
        requested_horizons=horizons,
        maximum_reference_age_days=(args.maximum_reference_age_days),
    )

    report.update(
        {
            "source_feature_manifest_sha256": snapshot["feature_manifest_sha256"],
            "source_feature_file_sha256": snapshot["feature_file_sha256"],
            "source_split_manifest_sha256": split_hash,
            "source_test_report_sha256": test_hash,
            "source_ml_report_sha256": ml_report_hash,
            "source_capability_sha256": file_sha256(args.capability_report),
            "source_threshold_sha256": file_sha256(args.threshold_report),
            "source_uncertainty_sha256": file_sha256(args.uncertainty_report),
        }
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
        "x",
        encoding="utf-8",
    ) as stream:
        json.dump(
            report,
            stream,
            indent=4,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "timeline"}

    print(json.dumps(summary, indent=4))

    print(f"Direct model inference timeline: {args.output}")


if __name__ == "__main__":
    main()
