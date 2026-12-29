"""Development-only live landslide classification inference."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from components.c3_forecasting.landslide_independent_evaluator import (
    EVALUATION_VERSION,
    apply_sigmoid_calibrator,
    load_verified_candidate,
    verify_document_checksum,
    verify_training_report,
)
from components.c3_forecasting.landslide_ml_training import (
    build_feature_matrix,
    load_json_document,
    predict_positive_scores,
    write_json_document,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

INFERENCE_VERSION = "landslide-live-inference-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "landslide_inference_config.json"

CONFIGURATION_IDENTITY_FIELDS = (
    "registry_sha256",
    "readiness_policy_sha256",
    "feature_config_sha256",
    "cross_sensor_config_sha256",
)


class LandslideInferenceConfig(BaseModel):
    """Live development inference policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        allow_inf_nan=False,
    )

    policy_version: str = "landslide-live-inference-policy-1.0.0"

    timezone: str = "Asia/Colombo"

    maximum_snapshot_age_seconds: int = Field(
        default=3600,
        ge=1,
    )

    minimum_available_feature_fraction: float = Field(
        default=0.8,
        gt=0.0,
        le=1.0,
    )

    @field_validator("timezone")
    @classmethod
    def validate_timezone(
        cls,
        value: str,
    ) -> str:
        try:
            ZoneInfo(value)
        except Exception as error:
            raise ValueError("Invalid inference timezone") from error

        return value


def load_landslide_inference_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> LandslideInferenceConfig:
    """Load configurable inference policy."""

    return LandslideInferenceConfig.model_validate(load_json_document(path))


def parse_timestamp(value: str) -> datetime:
    """Parse and normalize a timezone-aware timestamp."""

    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")

    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return timestamp.astimezone(UTC)


def validate_horizons(
    horizons: list[int] | None,
) -> list[int] | None:
    """Validate explicitly requested forecasting horizons."""

    if horizons is None:
        return None

    if not horizons:
        raise ValueError("Requested horizons cannot be empty")

    for horizon in horizons:
        if type(horizon) is not int or horizon <= 0:
            raise ValueError("Forecast horizons must be positive integers")

    return sorted(set(horizons))


def snapshot_configuration(
    snapshot: dict,
) -> dict:
    """Read the configuration identity from a live snapshot."""

    configuration = {}

    for field in CONFIGURATION_IDENTITY_FIELDS:
        value = snapshot.get(field)

        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
        ):
            raise ValueError(f"Invalid snapshot configuration identity: {field}")

        configuration[field] = value

    return configuration


def verify_evaluation_report(
    *,
    evaluation_report: dict,
    training_report: dict,
    split_report: dict,
    dataset: dict,
) -> None:
    """Verify evaluation evidence and its parent identities."""

    verify_training_report(
        dataset=dataset,
        split_report=split_report,
        training_report=training_report,
    )

    verify_document_checksum(
        evaluation_report,
        "evaluation_report_sha256",
    )

    expected_fields = {
        "evaluation_version": EVALUATION_VERSION,
        "dataset_sha256": dataset["dataset_sha256"],
        "split_report_sha256": (split_report["split_report_sha256"]),
        "parent_training_report_sha256": (training_report["training_report_sha256"]),
        "training_run_id": training_report["run_id"],
        "source_origin": dataset["source_origin"],
        "models_retrained": False,
        "model_selection_using_test_performed": False,
        "independent_test_used_for_calibration": False,
        "production_approval": False,
    }

    for field, expected in expected_fields.items():
        if evaluation_report.get(field) != expected:
            raise ValueError(f"Evaluation report mismatch: {field}")

    artifacts = {item["group_id"]: item for item in training_report["artifacts"]}

    training_groups = {
        group["group_id"]: group
        for group in training_report["groups"]
        if group["selected_candidate"] is not None
    }

    evaluated_groups = set()

    for group in evaluation_report["groups"]:
        verify_document_checksum(
            group,
            "group_evaluation_sha256",
        )

        group_id = group["group_id"]

        if group_id in evaluated_groups:
            raise ValueError("Duplicate evaluation group")

        evaluated_groups.add(group_id)

        if group_id not in artifacts or group_id not in training_groups:
            raise ValueError("Unknown evaluated candidate group")

        artifact = artifacts[group_id]
        trained = training_groups[group_id]

        expected_group_fields = {
            "group_contract": trained["group_contract"],
            "feature_names": trained["feature_names"],
            "model": artifact["model"],
            "artifact_sha256": artifact["artifact_sha256"],
            "manifest_sha256": artifact["manifest_sha256"],
            "validation_predictions_reproduced": True,
        }

        for field, expected in expected_group_fields.items():
            if group.get(field) != expected:
                raise ValueError(f"Evaluated candidate mismatch: {field}")

        if canonical_sha256(group["group_contract"]) != group_id:
            raise ValueError("Evaluation group contract identity mismatch")

        calibration = group["calibration"]

        verify_document_checksum(
            calibration,
            "calibration_sha256",
        )

        if (
            calibration.get("calibration_partition") != "VALIDATION"
            or calibration.get("independent_test_used_for_calibration") is not False
        ):
            raise ValueError("Calibration partition isolation failed")

        evaluation = group["evaluation"]

        if (
            evaluation.get("independent_test_evaluated") is not True
            or evaluation.get("model_reselected_using_test") is not False
            or evaluation.get("calibration_refitted_using_test") is not False
        ):
            raise ValueError("Independent evaluation isolation failed")

    if evaluated_groups != set(artifacts):
        raise ValueError("Evaluation artifacts are incomplete")

    passed_groups = [
        group
        for group in evaluation_report["groups"]
        if group["evaluation"]["evaluation_policy_passed"]
    ]

    if len(evaluated_groups) != evaluation_report["evaluated_candidate_count"]:
        raise ValueError("Evaluated candidate count mismatch")

    if len(passed_groups) != evaluation_report["evaluation_policy_passed_count"]:
        raise ValueError("Evaluation policy passed count mismatch")

    expected_horizons = sorted(
        {group["group_contract"]["horizon_seconds"] for group in passed_groups}
    )

    if evaluation_report["research_supported_horizons_seconds"] != expected_horizons:
        raise ValueError("Evaluated horizon summary mismatch")


def index_zone_features(
    snapshot: dict,
) -> dict:
    """Index zone feature rows without merging duplicates."""

    rows = snapshot.get(
        "zone_feature_rows",
        [],
    )

    indexed = {}

    for row in rows:
        zone_id = row.get("zone_id")

        if not isinstance(zone_id, str) or not zone_id:
            raise ValueError("Invalid snapshot zone identity")

        if zone_id in indexed:
            raise ValueError("Duplicate snapshot zone feature row")

        indexed[zone_id] = row

    return indexed


def assess_feature_compatibility(
    *,
    snapshot: dict,
    zone_row: dict,
    group_contract: dict,
    config: LandslideInferenceConfig,
) -> dict:
    """Compare live features with the trained group contract."""

    reasons = []

    if group_contract["source_origin"] != snapshot["source_origin"]:
        reasons.append("SOURCE_ORIGIN_MISMATCH")

    if group_contract["zone_id"] != zone_row["zone_id"]:
        reasons.append("ZONE_IDENTITY_MISMATCH")

    if zone_row.get("source_origin", snapshot["source_origin"]) != snapshot["source_origin"]:
        reasons.append("ZONE_FEATURE_SOURCE_MISMATCH")

    row_origin = zone_row.get("forecast_origin")

    if row_origin is not None:
        if parse_timestamp(row_origin) != parse_timestamp(snapshot["forecast_origin"]):
            reasons.append("ZONE_FEATURE_ORIGIN_MISMATCH")

    if group_contract["feature_configuration"] != snapshot_configuration(snapshot):
        reasons.append("FEATURE_CONFIGURATION_MISMATCH")

    if group_contract["feature_schema_sha256"] != zone_row.get("feature_schema_sha256"):
        reasons.append("FEATURE_SCHEMA_MISMATCH")

    feature_names = group_contract["feature_names"]

    if (
        not isinstance(feature_names, list)
        or not feature_names
        or any(not isinstance(name, str) or not name for name in feature_names)
        or len(feature_names) != len(set(feature_names))
    ):
        raise ValueError("Invalid model feature order")

    features = zone_row["features"]

    missing_fields = [name for name in feature_names if name not in features]

    if missing_fields:
        reasons.append("REQUIRED_FEATURE_FIELDS_MISSING")

    ordered_features = {name: features[name] for name in feature_names if name in features}

    available_count = sum(value is not None for value in ordered_features.values())

    available_fraction = available_count / len(feature_names)

    if available_fraction < config.minimum_available_feature_fraction:
        reasons.append("INSUFFICIENT_FEATURE_AVAILABILITY")

    if not missing_fields:
        try:
            build_feature_matrix(
                [{"features": ordered_features}],
                feature_names,
            )
        except ValueError:
            reasons.append("INVALID_FEATURE_VALUES")

    return {
        "compatible": not reasons,
        "feature_names": list(feature_names),
        "features": ordered_features,
        "feature_count": len(feature_names),
        "available_feature_count": available_count,
        "missing_feature_count": (len(feature_names) - available_count),
        "available_feature_fraction": available_fraction,
        "missing_feature_fields": missing_fields,
        "reasons": reasons,
    }


def assess_temporal_readiness(
    *,
    snapshot: dict,
    training_report: dict,
    evaluation_report: dict,
    dataset: dict,
    as_of: datetime,
    config: LandslideInferenceConfig,
) -> list[str]:
    """Prevent stale forecasts and temporal leakage."""

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Inference time must be timezone-aware")

    origin = parse_timestamp(snapshot["forecast_origin"])

    history_start = parse_timestamp(snapshot["history_start"])

    reasons = []

    if history_start >= origin:
        reasons.append("INVALID_FEATURE_HISTORY_BOUNDARY")

    if origin > as_of:
        reasons.append("FUTURE_SNAPSHOT_ORIGIN")

    age_seconds = (as_of - origin).total_seconds()

    if age_seconds > config.maximum_snapshot_age_seconds:
        reasons.append("STALE_LIVE_SNAPSHOT")

    dataset_as_of = parse_timestamp(dataset["dataset_as_of"])

    training_created_at = parse_timestamp(training_report["created_at"])

    evaluation_created_at = parse_timestamp(evaluation_report["created_at"])

    if dataset_as_of > training_created_at or training_created_at > evaluation_created_at:
        reasons.append("INVALID_MODEL_EVIDENCE_CHRONOLOGY")

    if dataset_as_of > origin:
        reasons.append("DATASET_EVIDENCE_AFTER_FORECAST_ORIGIN")

    if training_created_at > origin:
        reasons.append("TRAINING_AFTER_FORECAST_ORIGIN")

    if evaluation_created_at > origin:
        reasons.append("EVALUATION_AFTER_FORECAST_ORIGIN")

    return reasons


def predict_window_scores(
    *,
    estimator,
    feature_compatibility: dict,
    calibration: dict,
) -> tuple[float, float]:
    """Run a frozen classifier and its existing calibrator."""

    if not feature_compatibility["compatible"]:
        raise ValueError("Incompatible live feature contract")

    matrix = build_feature_matrix(
        [
            {
                "features": (feature_compatibility["features"]),
            }
        ],
        feature_compatibility["feature_names"],
    )

    scores = predict_positive_scores(
        estimator,
        matrix,
    )

    calibrated = apply_sigmoid_calibrator(
        scores,
        calibration,
    )

    return (
        float(scores[0]),
        float(calibrated[0]),
    )


def make_forecast_window(
    *,
    zone_id: str,
    horizon_seconds: int,
    origin: datetime,
    timezone: str,
) -> dict:
    """Represent an exact future event window."""

    horizon = validate_horizons([horizon_seconds])[0]

    target_at = origin + timedelta(seconds=horizon)

    local_timezone = ZoneInfo(timezone)

    local_origin = origin.astimezone(local_timezone)

    local_target = target_at.astimezone(local_timezone)

    return {
        "zone_id": zone_id,
        "horizon_seconds": horizon,
        "forecast_origin": origin.isoformat(),
        "target_at": target_at.isoformat(),
        "local_forecast_origin": local_origin.isoformat(),
        "local_target_at": local_target.isoformat(),
        "target_local_date": local_target.date().isoformat(),
        "timezone": timezone,
        "target_semantics": ("EVENT_OCCURS_WITHIN_HALF_OPEN_FUTURE_WINDOW"),
        "window_start_inclusive": True,
        "window_end_inclusive": False,
    }


def build_landslide_inference_report(
    *,
    snapshot: dict,
    dataset: dict,
    split_report: dict,
    training_report: dict,
    evaluation_report: dict,
    run_directory: Path,
    config: LandslideInferenceConfig,
    as_of: datetime,
    requested_horizons: list[int] | None = None,
    trust_local_models: bool = False,
    allowed_group_ids: set[str] | None = None,
) -> dict:
    """Generate exact development-only landslide event windows."""

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Inference time must be timezone-aware")

    as_of = as_of.astimezone(UTC)

    if snapshot.get("snapshot_version") != "live-cross-sensor-snapshot-1.0.0":
        raise ValueError("Expected a live cross-sensor snapshot")

    verify_document_checksum(
        snapshot,
        "snapshot_sha256",
    )

    snapshot_configuration(snapshot)

    verify_evaluation_report(
        evaluation_report=evaluation_report,
        training_report=training_report,
        split_report=split_report,
        dataset=dataset,
    )

    requested = validate_horizons(requested_horizons)

    origin = parse_timestamp(snapshot["forecast_origin"])

    temporal_issues = assess_temporal_readiness(
        snapshot=snapshot,
        training_report=training_report,
        evaluation_report=evaluation_report,
        dataset=dataset,
        as_of=as_of,
        config=config,
    )

    zone_rows = index_zone_features(snapshot)

    evaluated_groups = evaluation_report["groups"]

    if allowed_group_ids is not None:
        known_group_ids = {group["group_id"] for group in evaluated_groups}

        if not allowed_group_ids.issubset(known_group_ids):
            raise ValueError("Requested landslide model group is unknown")

        evaluated_groups = [
            group for group in evaluated_groups if group["group_id"] in allowed_group_ids
        ]

    training_groups = {
        group["group_id"]: group
        for group in training_report["groups"]
        if group["selected_candidate"] is not None
    }

    artifacts = {item["group_id"]: item for item in training_report["artifacts"]}

    blockers = list(temporal_issues)

    if snapshot["source_origin"] != evaluation_report["source_origin"]:
        blockers.append("SOURCE_ORIGIN_MISMATCH")

    if snapshot.get("cross_sensor_features_generated") is not True or not zone_rows:
        blockers.append("NO_LIVE_ZONE_FEATURE_ROWS")

    forecasts = []

    loaded_model_count = 0

    zone_ids = sorted(
        set(zone_rows) | {group["group_contract"]["zone_id"] for group in evaluated_groups}
    )

    for zone_id in zone_ids:
        zone_groups = [
            group for group in evaluated_groups if group["group_contract"]["zone_id"] == zone_id
        ]

        if requested is None:
            horizons = sorted({group["group_contract"]["horizon_seconds"] for group in zone_groups})
        else:
            horizons = requested

        for horizon in horizons:
            window = make_forecast_window(
                zone_id=zone_id,
                horizon_seconds=horizon,
                origin=origin,
                timezone=config.timezone,
            )

            window.update(
                {
                    "status": "UNAVAILABLE",
                    "raw_development_score": None,
                    "calibrated_development_score": None,
                    "group_id": None,
                    "model": None,
                    "artifact_sha256": None,
                    "manifest_sha256": None,
                    "calibration_sha256": None,
                    "group_evaluation_sha256": None,
                    "feature_compatibility": None,
                    "reasons": [],
                    "field_probability_verified": False,
                    "automatic_warning_authorized": False,
                    "production_approval": False,
                }
            )

            horizon_groups = [
                group
                for group in zone_groups
                if (group["group_contract"]["horizon_seconds"] == horizon)
            ]

            if not horizon_groups:
                window["status"] = "UNSUPPORTED_HORIZON"

                window["reasons"] = ["NO_EVALUATED_MODEL_FOR_ZONE_HORIZON"]

            elif blockers:
                window["reasons"] = list(blockers)

            elif parse_timestamp(window["target_at"]) <= as_of:
                window["status"] = "EXPIRED_FORECAST_WINDOW"

                window["reasons"] = ["FORECAST_TARGET_ALREADY_REACHED"]

            elif zone_id not in zone_rows:
                window["reasons"] = ["LIVE_ZONE_FEATURE_ROW_MISSING"]

            else:
                compatible = []

                compatibility_reasons = set()

                for group in horizon_groups:
                    if (
                        group["evaluation"]["evaluation_policy_passed"] is not True
                        or group["calibration"]["fitted"] is not True
                    ):
                        compatibility_reasons.add("INDEPENDENT_EVALUATION_NOT_PASSED")

                        continue

                    assessment = assess_feature_compatibility(
                        snapshot=snapshot,
                        zone_row=zone_rows[zone_id],
                        group_contract=(group["group_contract"]),
                        config=config,
                    )

                    if not assessment["compatible"]:
                        compatibility_reasons.update(assessment["reasons"])

                        continue

                    compatible.append(
                        (
                            group,
                            assessment,
                        )
                    )

                if not compatible:
                    window["status"] = "REVIEW_REQUIRED"

                    window["reasons"] = sorted(compatibility_reasons)

                elif len(compatible) > 1:
                    window["status"] = "REVIEW_REQUIRED"

                    window["reasons"] = ["AMBIGUOUS_COMPATIBLE_EVALUATED_MODELS"]

                elif not trust_local_models:
                    window["reasons"] = ["EXPLICIT_LOCAL_MODEL_TRUST_REQUIRED"]

                else:
                    group, assessment = compatible[0]

                    group_id = group["group_id"]

                    estimator, manifest = load_verified_candidate(
                        run_directory=run_directory,
                        artifact=artifacts[group_id],
                        group_report=(training_groups[group_id]),
                        training_report=training_report,
                        trust_local_models=True,
                    )

                    loaded_model_count += 1

                    raw_score, calibrated_score = predict_window_scores(
                        estimator=estimator,
                        feature_compatibility=assessment,
                        calibration=group["calibration"],
                    )

                    window.update(
                        {
                            "status": ("DEVELOPMENT_SCORE_AVAILABLE"),
                            "raw_development_score": raw_score,
                            "calibrated_development_score": (calibrated_score),
                            "group_id": group_id,
                            "model": manifest["model"],
                            "artifact_sha256": (manifest["artifact_sha256"]),
                            "manifest_sha256": (manifest["manifest_sha256"]),
                            "calibration_sha256": (group["calibration"]["calibration_sha256"]),
                            "group_evaluation_sha256": (group["group_evaluation_sha256"]),
                            "feature_compatibility": assessment,
                            "reasons": [],
                        }
                    )

            window["snapshot_sha256"] = snapshot["snapshot_sha256"]

            window["source_origin"] = snapshot["source_origin"]

            window["parent_evaluation_report_sha256"] = evaluation_report[
                "evaluation_report_sha256"
            ]

            window["forecast_window_sha256"] = canonical_sha256(window)

            forecasts.append(window)

    available = [
        window for window in forecasts if (window["status"] == "DEVELOPMENT_SCORE_AVAILABLE")
    ]

    zone_summaries = []

    for zone_id in zone_ids:
        zone_windows = [window for window in forecasts if window["zone_id"] == zone_id]

        zone_available_horizons = sorted(
            {window["horizon_seconds"] for window in available if window["zone_id"] == zone_id}
        )

        zone_summaries.append(
            {
                "zone_id": zone_id,
                "forecast_window_count": len(zone_windows),
                "available_horizons_seconds": (zone_available_horizons),
                "maximum_available_horizon_seconds": (
                    max(zone_available_horizons) if zone_available_horizons else None
                ),
                "unavailable_window_count": sum(
                    window["status"] != "DEVELOPMENT_SCORE_AVAILABLE" for window in zone_windows
                ),
                "continuous_coverage_verified": False,
            }
        )

    available_horizons = sorted({window["horizon_seconds"] for window in available})

    if not evaluated_groups:
        status = "NO_EVALUATED_LANDSLIDE_MODELS"

    elif not zone_rows:
        status = "NO_LIVE_ZONE_FEATURE_ROWS"

    elif blockers:
        status = "LIVE_INFERENCE_BLOCKED"

    elif not available:
        status = "NO_COMPATIBLE_LANDSLIDE_FORECASTS"

    else:
        status = "DEVELOPMENT_LANDSLIDE_SCORES_AVAILABLE"

    report = {
        "inference_version": INFERENCE_VERSION,
        "status": status,
        "source_origin": snapshot["source_origin"],
        "forecast_origin": origin.isoformat(),
        "inference_as_of": as_of.isoformat(),
        "timezone": config.timezone,
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "dataset_sha256": dataset["dataset_sha256"],
        "split_report_sha256": (split_report["split_report_sha256"]),
        "parent_training_report_sha256": (training_report["training_report_sha256"]),
        "parent_evaluation_report_sha256": (evaluation_report["evaluation_report_sha256"]),
        "inference_policy": config.model_dump(mode="json"),
        "requested_horizons_seconds": requested,
        "evaluated_model_count": len(evaluated_groups),
        "live_zone_feature_row_count": len(zone_rows),
        "loaded_model_count": loaded_model_count,
        "zone_count": len(zone_ids),
        "forecast_window_count": len(forecasts),
        "available_forecast_count": len(available),
        "unavailable_forecast_count": (len(forecasts) - len(available)),
        "available_horizons_seconds": available_horizons,
        "maximum_available_horizon_seconds": (
            max(available_horizons) if available_horizons else None
        ),
        "blockers": blockers,
        "zones": zone_summaries,
        "forecast_windows": forecasts,
        "dynamic_horizon_enabled": True,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "cross_horizon_coherence_verified": False,
        "continuous_coverage_verified": False,
        "models_retrained": False,
        "development_scores_generated": bool(available),
        "field_probability_verified": False,
        "operational_landslide_predictions_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["inference_report_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Command-line live landslide inference entry point."""

    parser = argparse.ArgumentParser(
        description=("Generate development-only landslide outlook scores")
    )

    parser.add_argument(
        "--snapshot",
        required=True,
    )

    parser.add_argument(
        "--dataset",
        required=True,
    )

    parser.add_argument(
        "--split",
        required=True,
    )

    parser.add_argument(
        "--training-report",
        required=True,
    )

    parser.add_argument(
        "--evaluation-report",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
    )

    parser.add_argument(
        "--horizons",
        type=int,
        nargs="+",
        default=None,
    )

    parser.add_argument(
        "--as-of",
        default=None,
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    parser.add_argument(
        "--trust-local-models",
        action="store_true",
    )

    args = parser.parse_args()

    training_report_path = Path(args.training_report)

    as_of = parse_timestamp(args.as_of) if args.as_of is not None else datetime.now(UTC)

    report = build_landslide_inference_report(
        snapshot=load_verified_snapshot(args.snapshot),
        dataset=load_json_document(args.dataset),
        split_report=load_json_document(args.split),
        training_report=load_json_document(training_report_path),
        evaluation_report=load_json_document(args.evaluation_report),
        run_directory=training_report_path.parent,
        config=load_landslide_inference_config(args.config),
        as_of=as_of,
        requested_horizons=args.horizons,
        trust_local_models=args.trust_local_models,
    )

    write_json_document(
        Path(args.output),
        report,
    )

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in (
            "zones",
            "forecast_windows",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(f"Live landslide inference report: {args.output}")


if __name__ == "__main__":
    main()
