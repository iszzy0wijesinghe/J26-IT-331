"""Automatic development champion selection for GeoNex C3."""

import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path

from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
    parse_timestamp,
    require_finite_number,
    require_positive_integer,
)
from components.c3_forecasting.operational_ml_inference import (
    read_registry_file,
    sha256_bytes,
    verify_registered_candidate,
)
from components.c3_forecasting.operational_ml_training import (
    candidate_rank,
    canonical_sha256,
)
from components.c3_forecasting.operational_model_compatibility import (
    OperationalModelManifest,
)

CHAMPION_SELECTION_VERSION = "operational-champion-selection-1.0.0"

SELECTED = "DEVELOPMENT_CHAMPION_SELECTED"

INCOMPARABLE = "INCOMPARABLE_VALIDATION_EVIDENCE"

NO_ELIGIBLE = "NO_ELIGIBLE_MODEL"

MODEL_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def validate_row_ids(
    values: object,
    name: str,
) -> list[str]:
    """Validate an identified collection of evaluation observations."""

    if not isinstance(values, list) or not values:
        raise ValueError(f"Missing row identities: {name}")

    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(f"Invalid row identities: {name}")

    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate row identities: {name}")

    return values


def validate_validation_metadata(
    metadata: dict,
) -> dict:
    """Validate the candidate's recorded validation evidence."""

    validation = metadata["validation_results"]

    if not isinstance(validation, dict):
        raise ValueError("Invalid validation results")

    if validation.get("eligible_for_selection") is not True:
        raise ValueError("Validation policy did not pass")

    if validation.get("rejection_reasons") != []:
        raise ValueError("Candidate has validation rejection reasons")

    training_ids = validate_row_ids(
        metadata.get("training_row_ids"),
        "training",
    )

    validation_ids = validate_row_ids(
        metadata.get("validation_row_ids"),
        "validation",
    )

    if set(training_ids).intersection(validation_ids):
        raise ValueError("Training and validation rows overlap")

    if metadata.get("training_example_count") != len(training_ids):
        raise ValueError("Training example count mismatch")

    if metadata.get("validation_example_count") != len(validation_ids):
        raise ValueError("Validation example count mismatch")

    scored_count = require_positive_integer(
        validation["validation_examples"],
        "Validation example count",
    )

    planned_count = require_positive_integer(
        validation["planned_validation_examples"],
        "Planned validation example count",
    )

    if scored_count > planned_count:
        raise ValueError("Scored count exceeds planned count")

    if scored_count > len(validation_ids):
        raise ValueError("Scored count exceeds identified observations")

    if validation["common_target_count"] != scored_count:
        raise ValueError("Common target count mismatch")

    expected_coverage = scored_count / planned_count

    for field in (
        "validation_coverage",
        "common_target_coverage",
    ):
        value = require_finite_number(
            validation[field],
            field,
        )

        if not 0.0 <= value <= 1.0:
            raise ValueError(f"Invalid coverage: {field}")

        if not math.isclose(
            value,
            expected_coverage,
            rel_tol=1e-9,
            abs_tol=1e-12,
        ):
            raise ValueError(f"Coverage mismatch: {field}")

    metrics = validation["candidate_metrics"]

    if metrics["sample_count"] != scored_count:
        raise ValueError("Candidate metric sample count mismatch")

    for field in ("mae", "rmse"):
        value = require_finite_number(
            metrics[field],
            field,
        )

        if value < 0:
            raise ValueError(f"Negative validation metric: {field}")

    improvement = require_finite_number(
        validation["improvement_percent"],
        "Baseline improvement",
    )

    if improvement <= 0:
        raise ValueError("No positive validation baseline improvement")

    return {
        "validation": validation,
        "scored_count": scored_count,
        "planned_count": planned_count,
        "all_identified_rows_scored": (scored_count == len(validation_ids)),
    }


def build_validation_cohort(
    metadata: dict,
) -> str:
    """Identify candidates with comparable validation evidence."""

    details = validate_validation_metadata(metadata)

    cohort = {
        "source_origin": metadata["source_origin"],
        "zone_id": metadata["zone_id"],
        "sensor_instance_id": (metadata["target_sensor_instance_id"]),
        "family": metadata["target_family"],
        "canonical_unit": metadata["target_canonical_unit"],
        "calibration_version": (metadata["target_calibration_version"]),
        "horizon_seconds": metadata["horizon_seconds"],
        "training_dataset_sha256": (metadata["training_dataset_sha256"]),
        "training_split_sha256": (metadata["training_split_sha256"]),
        "registry_sha256": metadata["registry_sha256"],
        "readiness_policy_sha256": (metadata["readiness_policy_sha256"]),
        "feature_config_sha256": (metadata["feature_config_sha256"]),
        "cross_sensor_config_sha256": (metadata["cross_sensor_config_sha256"]),
        "training_row_ids": sorted(metadata["training_row_ids"]),
        "validation_row_ids": sorted(metadata["validation_row_ids"]),
        "planned_validation_examples": (details["planned_count"]),
        "ml_configuration": metadata["ml_configuration"],
        "runtime_versions": metadata["runtime_versions"],
    }

    return canonical_sha256(cohort)


def load_verified_selection_metadata(
    *,
    prediction: dict,
    registry_directory: Path,
) -> dict:
    """Reverify registered evidence without loading a model."""

    model_id = prediction["model_id"]

    if not MODEL_ID_PATTERN.fullmatch(model_id):
        raise ValueError("Invalid registered model identity")

    root = registry_directory.resolve()

    directory = root / model_id

    manifest_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="manifest.json",
    )

    manifest = OperationalModelManifest.model_validate_json(manifest_bytes)

    receipt, _, verification = verify_registered_candidate(
        directory=directory,
        root=root,
        manifest=manifest,
    )

    if verification.get("evaluation_policy_passed") is not True:
        raise ValueError("Independent verification failed")

    if parse_timestamp(receipt["registered_at"]) > parse_timestamp(prediction["forecast_origin"]):
        raise ValueError("Registration occurred after forecast origin")

    if parse_timestamp(manifest.evaluation_completed_at.isoformat()) > parse_timestamp(
        prediction["forecast_origin"]
    ):
        raise ValueError("Evaluation occurred after forecast origin")

    expected_prediction_identity = {
        "model_id": manifest.model_id,
        "model_name": receipt["model_name"],
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "sensor_instance_id": (manifest.target_sensor_instance_id),
        "family": manifest.target_family,
        "canonical_unit": manifest.target_canonical_unit,
        "calibration_version": (manifest.target_calibration_version),
        "horizon_seconds": manifest.horizon_seconds,
        "model_artifact_sha256": (manifest.model_artifact_sha256),
        "model_contract_sha256": (receipt["model_contract_sha256"]),
        "registration_receipt_sha256": (receipt["registration_receipt_sha256"]),
    }

    for field, expected in expected_prediction_identity.items():
        if prediction.get(field) != expected:
            raise ValueError(f"Prediction model identity mismatch: {field}")

    metadata_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="candidate_metadata.json",
    )

    if sha256_bytes(metadata_bytes) != receipt["candidate_metadata_file_sha256"]:
        raise ValueError("Candidate metadata checksum mismatch")

    metadata = json.loads(metadata_bytes.decode("utf-8"))

    if metadata.get("candidate_metadata_sha256") != receipt["candidate_metadata_sha256"]:
        raise ValueError("Candidate metadata identity mismatch")

    return metadata


def build_ranked_candidate(
    *,
    prediction: dict,
    metadata: dict,
) -> dict:
    """Prepare one verified candidate for development selection."""

    details = validate_validation_metadata(metadata)

    validation = details["validation"]

    rank = candidate_rank(
        {
            "model_name": prediction["model_name"],
            "validation": validation,
        }
    )

    return {
        "model_id": prediction["model_id"],
        "model_name": prediction["model_name"],
        "prediction_id": prediction["prediction_id"],
        "prediction": prediction,
        "validation_cohort_sha256": (build_validation_cohort(metadata)),
        "validation_mae": float(rank[0]),
        "validation_rmse": float(rank[1]),
        "validation_coverage": (validation["validation_coverage"]),
        "validation_example_count": (details["scored_count"]),
        "planned_validation_example_count": (details["planned_count"]),
        "all_identified_validation_rows_scored": (details["all_identified_rows_scored"]),
        "baseline_improvement_percent": (validation["improvement_percent"]),
        "independent_verification_passed": True,
        "model_artifact_deserialized": False,
        "production_approval": False,
    }


def selection_group_key(
    prediction: dict,
) -> tuple:
    """Keep model selection specific to each forecast target."""

    return (
        prediction["source_origin"],
        prediction["zone_id"],
        prediction["sensor_instance_id"],
        prediction["family"],
        prediction["canonical_unit"],
        prediction["calibration_version"],
        prediction["horizon_seconds"],
    )


def select_group_champion(
    candidates: list[dict],
) -> tuple[dict | None, str]:
    """Select only from eligible and comparable candidates."""

    if not candidates:
        return None, NO_ELIGIBLE

    if len(candidates) == 1:
        return candidates[0], SELECTED

    cohorts = {candidate["validation_cohort_sha256"] for candidate in candidates}

    if len(cohorts) != 1:
        return None, INCOMPARABLE

    if not all(candidate["all_identified_validation_rows_scored"] for candidate in candidates):
        return None, INCOMPARABLE

    winner = min(
        candidates,
        key=lambda candidate: (
            candidate["validation_mae"],
            candidate["validation_rmse"],
            candidate["model_name"],
            candidate["model_id"],
        ),
    )

    return winner, SELECTED


def build_champion_projection(
    *,
    inference_report: dict,
    predictions: list[dict],
    selection_completed: bool,
) -> dict:
    """Create a derived timeline input without modifying inference."""

    projection = {
        "inference_version": (inference_report["inference_version"]),
        "status": "CHAMPION_SELECTED_PROJECTION",
        "projection_type": ("DEVELOPMENT_CHAMPION_SELECTION"),
        "parent_original_inference_report_sha256": (inference_report["inference_report_sha256"]),
        "source_origin": inference_report["source_origin"],
        "forecast_origin": inference_report["forecast_origin"],
        "snapshot_sha256": inference_report["snapshot_sha256"],
        "requested_horizon_seconds": (inference_report.get("requested_horizon_seconds")),
        "prediction_count": len(predictions),
        "generated_horizons_seconds": sorted(
            {prediction["horizon_seconds"] for prediction in predictions}
        ),
        "predictions": predictions,
        "predictions_generated": bool(predictions),
        "development_forecasts_only": True,
        "champion_selection_completed": selection_completed,
        "landslide_predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    projection["inference_report_sha256"] = canonical_sha256(projection)

    return projection


def build_operational_champion_selection(
    *,
    inference_report: dict,
    registry_directory: str | Path,
    timezone_name: str = "Asia/Colombo",
) -> dict:
    """Select development champions and construct their timeline."""

    # Reuse the existing timeline validation to verify the
    # parent inference report and all prediction identities.

    original_timeline = build_operational_forecast_timeline(
        inference_report,
        timezone_name=timezone_name,
    )

    registry_directory = Path(registry_directory)

    grouped_predictions = defaultdict(list)

    for prediction in inference_report["predictions"]:
        key = selection_group_key(prediction)

        grouped_predictions[key].append(prediction)

    decisions = []

    selected_predictions = []

    total_eligible = 0

    total_rejected = 0

    for key in sorted(grouped_predictions):
        predictions = sorted(
            grouped_predictions[key],
            key=lambda prediction: prediction["model_id"],
        )

        eligible = []

        rejected = []

        for prediction in predictions:
            try:
                metadata = load_verified_selection_metadata(
                    prediction=prediction,
                    registry_directory=registry_directory,
                )

                candidate = build_ranked_candidate(
                    prediction=prediction,
                    metadata=metadata,
                )

                eligible.append(candidate)

            except (
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OSError,
                ArithmeticError,
            ) as error:
                rejected.append(
                    {
                        "model_id": prediction["model_id"],
                        "prediction_id": (prediction["prediction_id"]),
                        "status": "CANDIDATE_REJECTED",
                        "reason": str(error),
                    }
                )

        winner, status = select_group_champion(eligible)

        if winner is not None:
            selected_predictions.append(winner["prediction"])

        total_eligible += len(eligible)

        total_rejected += len(rejected)

        decisions.append(
            {
                "source_origin": key[0],
                "zone_id": key[1],
                "sensor_instance_id": key[2],
                "family": key[3],
                "canonical_unit": key[4],
                "calibration_version": key[5],
                "horizon_seconds": key[6],
                "status": status,
                "original_candidate_count": len(predictions),
                "eligible_candidate_count": len(eligible),
                "rejected_candidate_count": len(rejected),
                "selected_model_id": (winner["model_id"] if winner is not None else None),
                "selected_prediction_id": (winner["prediction_id"] if winner is not None else None),
                "selected_model_name": (winner["model_name"] if winner is not None else None),
                "selected_validation_mae": (
                    winner["validation_mae"] if winner is not None else None
                ),
                "original_prediction_ids": [
                    prediction["prediction_id"] for prediction in predictions
                ],
                "eligible_candidates": eligible,
                "rejected_candidates": rejected,
                "production_approval": False,
            }
        )

    selected_count = len(selected_predictions)

    group_count = len(decisions)

    unresolved_count = group_count - selected_count

    selection_completed = group_count > 0 and unresolved_count == 0

    if not group_count:
        status = "NO_FORECAST_CANDIDATES"

    elif not selected_count:
        status = "NO_CHAMPIONS_SELECTED"

    elif unresolved_count:
        status = "PARTIAL_CHAMPION_SELECTION"

    else:
        status = "DEVELOPMENT_CHAMPIONS_SELECTED"

    projection = build_champion_projection(
        inference_report=inference_report,
        predictions=selected_predictions,
        selection_completed=selection_completed,
    )

    timeline = build_operational_forecast_timeline(
        projection,
        timezone_name=timezone_name,
    )

    # This is a new, derived timeline. The original inference
    # report and original candidate timeline remain unchanged.

    timeline["champion_selection_completed"] = selection_completed

    timeline["parent_original_inference_report_sha256"] = inference_report[
        "inference_report_sha256"
    ]

    timeline["unresolved_selection_group_count"] = unresolved_count

    timeline.pop("timeline_sha256")

    timeline["timeline_sha256"] = canonical_sha256(timeline)

    report = {
        "selection_version": CHAMPION_SELECTION_VERSION,
        "status": status,
        "source_origin": inference_report["source_origin"],
        "forecast_origin": inference_report["forecast_origin"],
        "snapshot_sha256": inference_report["snapshot_sha256"],
        "parent_inference_report_sha256": (inference_report["inference_report_sha256"]),
        "original_timeline_sha256": (original_timeline["timeline_sha256"]),
        "requested_horizon_seconds": (inference_report.get("requested_horizon_seconds")),
        "input_prediction_count": (inference_report["prediction_count"]),
        "selection_group_count": group_count,
        "eligible_candidate_count": total_eligible,
        "rejected_candidate_count": total_rejected,
        "selected_champion_count": selected_count,
        "unresolved_selection_group_count": (unresolved_count),
        "selected_horizons_seconds": sorted(
            {prediction["horizon_seconds"] for prediction in selected_predictions}
        ),
        "ranking_policy": ("COMPARABLE_VALIDATION_MAE_RMSE"),
        "independent_test_used_for_ranking": False,
        "decisions": decisions,
        "champion_projection": projection,
        "champion_timeline": timeline,
        "champion_selection_completed": selection_completed,
        "champion_timeline_generated": selected_count > 0,
        "dynamic_horizon_enabled": True,
        "model_artifacts_deserialized": False,
        "development_forecasts_only": True,
        "models_retrained": False,
        "risk_thresholds_adapted": False,
        "landslide_predictions_generated": False,
        "automatic_learning_performed": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["champion_selection_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Run the operational champion selection CLI."""

    parser = argparse.ArgumentParser(
        description=("Select GeoNex C3 development forecast champions")
    )

    parser.add_argument(
        "--inference-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--registry-directory",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--timezone",
        default="Asia/Colombo",
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    inference_report = json.loads(args.inference_report.read_text(encoding="utf-8-sig"))

    report = build_operational_champion_selection(
        inference_report=inference_report,
        registry_directory=args.registry_directory,
        timezone_name=args.timezone,
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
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

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in (
            "decisions",
            "champion_projection",
            "champion_timeline",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )
    )

    print(f"Operational champion selection: {args.output}")


if __name__ == "__main__":
    main()
