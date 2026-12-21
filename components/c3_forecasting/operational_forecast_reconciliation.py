"""Reconcile GeoNex C3 development forecasts with Golden observations."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from components.c3_forecasting.config import load_golden_schema
from components.c3_forecasting.golden_reader import GoldenDBReader
from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
    parse_timestamp,
    require_finite_number,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.operational_model_compatibility import (
    validate_snapshot,
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    load_sensor_registry,
)
from database.session import create_database_engine
from shared.enums import SourceOrigin

RECONCILIATION_VERSION = "operational-forecast-reconciliation-1.0.0"

RECONCILED = "RECONCILED_VERIFIED_ACTUAL"

PENDING = "PENDING_TARGET_TIME"

MISSING = "NO_AVAILABLE_ACTUAL"

INELIGIBLE = "ACTUAL_EVIDENCE_INELIGIBLE"

AMBIGUOUS = "AMBIGUOUS_ACTUAL_EVIDENCE"

CONTRACT_MISMATCH = "SENSOR_CONTRACT_MISMATCH"


def validate_reconciliation_inputs(
    *,
    inference_report: dict,
    snapshot: dict,
    registry: SensorRegistry,
    as_of: datetime,
) -> None:
    """Validate forecast, snapshot and current registry identity."""

    build_operational_forecast_timeline(inference_report)

    validate_snapshot(snapshot)

    if snapshot["snapshot_sha256"] != inference_report["snapshot_sha256"]:
        raise ValueError("Forecast snapshot checksum mismatch")

    if snapshot["source_origin"] != inference_report["source_origin"]:
        raise ValueError("Forecast snapshot source mismatch")

    if parse_timestamp(snapshot["forecast_origin"]) != parse_timestamp(
        inference_report["forecast_origin"]
    ):
        raise ValueError("Forecast snapshot origin mismatch")

    source = SourceOrigin(inference_report["source_origin"])

    if source.value not in {
        "PHYSICAL_DEMO",
        "SIMULATED",
        "SYNTHETIC",
    }:
        raise ValueError("Unsupported operational source origin")

    registry_digest = configuration_digest(registry.config)

    if registry_digest != snapshot["registry_sha256"]:
        raise ValueError("Sensor registry differs from original forecast registry")

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Reconciliation cutoff must be timezone-aware")

    if as_of < parse_timestamp(inference_report["forecast_origin"]):
        raise ValueError("Reconciliation cutoff precedes forecast origin")


def actual_identity(record) -> tuple:
    """Identify one observation without mixing sources or sensors."""

    observation = record.observation

    return (
        record.source_origin.value,
        observation.zone_id,
        observation.sensor_instance_id,
        observation.observed_at.astimezone(UTC),
    )


def prediction_target_identity(
    prediction: dict,
) -> tuple:
    """Identify the exact observation required by a prediction."""

    return (
        prediction["source_origin"],
        prediction["zone_id"],
        prediction["sensor_instance_id"],
        parse_timestamp(prediction["target_at"]),
    )


def build_actual_index(
    records,
    *,
    as_of: datetime,
) -> dict:
    """Index observations that were actually available by cutoff."""

    groups = defaultdict(list)

    for record in records:
        if not record.is_available_as_of(as_of):
            continue

        groups[actual_identity(record)].append(record)

    return dict(groups)


def unique_actual_records(
    records,
) -> list:
    """Remove identical repeated events without hiding conflicts."""

    unique = []

    for record in records:
        if record not in unique:
            unique.append(record)

    return unique


def build_base_result(
    prediction: dict,
) -> dict:
    """Preserve prediction identity and original forecast value."""

    return {
        "prediction_id": prediction["prediction_id"],
        "model_id": prediction["model_id"],
        "model_name": prediction["model_name"],
        "model_artifact_sha256": (prediction["model_artifact_sha256"]),
        "model_contract_sha256": (prediction.get("model_contract_sha256")),
        "registration_receipt_sha256": (prediction.get("registration_receipt_sha256")),
        "snapshot_sha256": prediction["snapshot_sha256"],
        "source_origin": prediction["source_origin"],
        "zone_id": prediction["zone_id"],
        "sensor_instance_id": prediction["sensor_instance_id"],
        "family": prediction["family"],
        "canonical_unit": prediction["canonical_unit"],
        "calibration_version": prediction["calibration_version"],
        "forecast_origin": prediction["forecast_origin"],
        "horizon_seconds": prediction["horizon_seconds"],
        "target_at": prediction["target_at"],
        "predicted_value": prediction["predicted_value"],
        "persistence_value": prediction.get("persistence_value"),
        "actual_value": None,
        "actual_event_id": None,
        "actual_observation_id": None,
        "actual_observed_at": None,
        "actual_available_at": None,
        "actual_stored_at": None,
        "actual_trust_label": None,
        "actual_credibility_label": None,
        "actual_recovery_provenance": None,
        "actual_is_estimated": None,
        "actual_quality_score": None,
        "c4_assessment_id": None,
        "c1_assessment_id": None,
        "c2_recovery_event_id": None,
        "signed_error": None,
        "absolute_error": None,
        "squared_error": None,
        "persistence_absolute_error": None,
        "actual_reconciled": False,
        "actual_evidence_verified": False,
        "prospective_issuance_verified": False,
        "eligible_for_uncertainty_calibration": False,
        "eligible_for_automatic_learning": False,
        "production_approval": False,
        "issues": [],
    }


def mark_unresolved(
    result: dict,
    status: str,
    reason: str,
) -> dict:
    """Keep unresolved forecasts without fabricating actuals."""

    result["status"] = status

    result["issues"].append(reason)

    return result


def reconcile_prediction(
    *,
    prediction: dict,
    actual_index: dict,
    registry: SensorRegistry,
    as_of: datetime,
) -> dict:
    """Reconcile one exact development forecast target."""

    result = build_base_result(prediction)

    target_at = parse_timestamp(prediction["target_at"])

    if target_at > as_of:
        return mark_unresolved(
            result,
            PENDING,
            "Forecast target has not matured",
        )

    candidates = unique_actual_records(
        actual_index.get(
            prediction_target_identity(prediction),
            [],
        )
    )

    if not candidates:
        return mark_unresolved(
            result,
            MISSING,
            "No exact Golden observation available by cutoff",
        )

    if len(candidates) != 1:
        return mark_unresolved(
            result,
            AMBIGUOUS,
            "Multiple Golden observations exist for the exact target",
        )

    record = candidates[0]

    observation = record.observation

    if not record.is_eligible:
        return mark_unresolved(
            result,
            INELIGIBLE,
            "Golden observation is not eligible",
        )

    # A recovered or estimated substitute is not an
    # independent direct measurement for this reconciliation.

    if observation.is_estimated or observation.c2_recovery_event_id is not None:
        return mark_unresolved(
            result,
            INELIGIBLE,
            "Recovered or estimated observation excluded",
        )

    if not observation.c4_assessment_id:
        return mark_unresolved(
            result,
            INELIGIBLE,
            "Missing C4 assessment identity",
        )

    if not observation.c1_assessment_id:
        return mark_unresolved(
            result,
            INELIGIBLE,
            "Missing C1 assessment identity",
        )

    if (
        observation.available_at < observation.observed_at
        or record.stored_at < observation.observed_at
    ):
        return mark_unresolved(
            result,
            INELIGIBLE,
            "Invalid actual observation timestamps",
        )

    try:
        sensor = registry.get_sensor(
            prediction["zone_id"],
            prediction["sensor_instance_id"],
        )

        family = registry.get_family(sensor.family)

        if not sensor.enabled:
            raise ValueError("Target sensor is disabled")

        if sensor.backup_for_sensor_id is not None:
            raise ValueError("Backup sensor is not a primary target")

        if sensor.device_id != observation.device_id:
            raise ValueError("Actual device identity mismatch")

        if sensor.family != prediction["family"]:
            raise ValueError("Actual sensor family mismatch")

        if sensor.calibration_version != prediction["calibration_version"]:
            raise ValueError("Calibration version mismatch")

        if family.canonical_unit != prediction["canonical_unit"]:
            raise ValueError("Canonical measurement unit mismatch")

        actual_value = registry.normalize(
            zone_id=observation.zone_id,
            sensor_instance_id=observation.sensor_instance_id,
            device_id=observation.device_id,
            value=observation.value,
            unit=observation.unit,
        )

        actual_value = require_finite_number(
            actual_value,
            "Normalized actual value",
        )

        predicted_value = require_finite_number(
            prediction["predicted_value"],
            "Predicted value",
        )

    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ArithmeticError,
    ) as error:
        return mark_unresolved(
            result,
            CONTRACT_MISMATCH,
            str(error),
        )

    signed_error = actual_value - predicted_value

    absolute_error = abs(signed_error)

    squared_error = signed_error**2

    require_finite_number(
        squared_error,
        "Squared forecast error",
    )

    persistence_absolute_error = None

    persistence = prediction.get("persistence_value")

    if persistence is not None:
        persistence = require_finite_number(
            persistence,
            "Persistence forecast",
        )

        persistence_absolute_error = abs(actual_value - persistence)

    result.update(
        {
            "status": RECONCILED,
            "actual_value": actual_value,
            "actual_event_id": record.event_id,
            "actual_observation_id": (observation.golden_observation_id),
            "actual_observed_at": (observation.observed_at.isoformat()),
            "actual_available_at": (observation.available_at.isoformat()),
            "actual_stored_at": record.stored_at.isoformat(),
            "actual_trust_label": (observation.trust_label.value),
            "actual_credibility_label": (observation.credibility_label.value),
            "actual_recovery_provenance": (observation.recovery_provenance.value),
            "actual_is_estimated": observation.is_estimated,
            "actual_quality_score": observation.quality_score,
            "c4_assessment_id": observation.c4_assessment_id,
            "c1_assessment_id": observation.c1_assessment_id,
            "c2_recovery_event_id": (observation.c2_recovery_event_id),
            "signed_error": signed_error,
            "absolute_error": absolute_error,
            "squared_error": squared_error,
            "persistence_absolute_error": (persistence_absolute_error),
            "actual_reconciled": True,
            "actual_evidence_verified": True,
        }
    )

    return result


def build_error_group_key(
    row: dict,
) -> tuple:
    """Keep performance measurements independently grouped."""

    return (
        row["source_origin"],
        row["zone_id"],
        row["sensor_instance_id"],
        row["family"],
        row["canonical_unit"],
        row["calibration_version"],
        row["model_id"],
        row["model_artifact_sha256"],
        row["horizon_seconds"],
    )


def build_error_summaries(
    rows: list[dict],
) -> list[dict]:
    """Calculate descriptive error statistics by model and horizon."""

    groups = defaultdict(list)

    for row in rows:
        groups[build_error_group_key(row)].append(row)

    summaries = []

    for key in sorted(groups):
        group = groups[key]

        reconciled = [row for row in group if row["actual_reconciled"]]

        matured_count = sum(row["status"] != PENDING for row in group)

        count = len(reconciled)

        mae = sum(row["absolute_error"] for row in reconciled) / count if count else None

        rmse = (sum(row["squared_error"] for row in reconciled) / count) ** 0.5 if count else None

        bias = sum(row["signed_error"] for row in reconciled) / count if count else None

        summaries.append(
            {
                "source_origin": key[0],
                "zone_id": key[1],
                "sensor_instance_id": key[2],
                "family": key[3],
                "canonical_unit": key[4],
                "calibration_version": key[5],
                "model_id": key[6],
                "model_artifact_sha256": key[7],
                "horizon_seconds": key[8],
                "prediction_count": len(group),
                "matured_prediction_count": matured_count,
                "reconciled_prediction_count": count,
                "reconciliation_coverage": (count / matured_count if matured_count else None),
                "mae": mae,
                "rmse": rmse,
                "mean_signed_error": bias,
                "unique_actual_observation_count": len(
                    {row["actual_observation_id"] for row in reconciled}
                ),
                "descriptive_statistics_only": True,
                "production_approval": False,
            }
        )

    return summaries


def build_operational_reconciliation(
    *,
    inference_report: dict,
    snapshot: dict,
    registry: SensorRegistry,
    reader: GoldenDBReader | None,
    as_of: datetime,
) -> dict:
    """Reconcile original forecasts with available Golden evidence."""

    validate_reconciliation_inputs(
        inference_report=inference_report,
        snapshot=snapshot,
        registry=registry,
        as_of=as_of,
    )

    predictions = inference_report["predictions"]

    matured = [
        prediction
        for prediction in predictions
        if parse_timestamp(prediction["target_at"]) <= as_of
    ]

    records = []

    rejected_count = 0

    database_read_performed = False

    if matured:
        if reader is None:
            raise ValueError("Golden reader required for matured forecasts")

        target_times = [parse_timestamp(prediction["target_at"]) for prediction in matured]

        # Expand by one microsecond so exact boundary targets
        # remain included regardless of range-end convention.

        start_time = min(target_times) - timedelta(microseconds=1)

        end_time = max(target_times) + timedelta(microseconds=1)

        read_result = reader.read(
            as_of=as_of,
            source_origins=[SourceOrigin(inference_report["source_origin"])],
            zone_ids=sorted({prediction["zone_id"] for prediction in matured}),
            sensor_instance_ids=sorted(
                {prediction["sensor_instance_id"] for prediction in matured}
            ),
            start_time=start_time,
            end_time=end_time,
        )

        records = read_result.records

        rejected_count = len(read_result.rejected_records)

        database_read_performed = True

    actual_index = build_actual_index(
        records,
        as_of=as_of,
    )

    rows = [
        reconcile_prediction(
            prediction=prediction,
            actual_index=actual_index,
            registry=registry,
            as_of=as_of,
        )
        for prediction in sorted(
            predictions,
            key=lambda item: (
                item["target_at"],
                item["zone_id"],
                item["sensor_instance_id"],
                item["model_id"],
            ),
        )
    ]

    counts = Counter(row["status"] for row in rows)

    reconciled_count = counts[RECONCILED]

    matured_count = len(matured)

    if not predictions:
        status = "NO_FORECASTS_TO_RECONCILE"

    elif not matured_count:
        status = "AWAITING_FORECAST_MATURITY"

    elif not reconciled_count:
        status = "NO_VERIFIED_ACTUALS"

    elif reconciled_count != len(predictions):
        status = "PARTIAL_RECONCILIATION"

    else:
        status = "RECONCILIATION_COMPLETED"

    report = {
        "reconciliation_version": RECONCILIATION_VERSION,
        "status": status,
        "source_origin": inference_report["source_origin"],
        "forecast_origin": inference_report["forecast_origin"],
        "reconciled_as_of": as_of.astimezone(UTC).isoformat(),
        "parent_inference_report_sha256": (inference_report["inference_report_sha256"]),
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "registry_sha256": snapshot["registry_sha256"],
        "target_alignment_policy": "EXACT_TIMESTAMP",
        "database_read_performed": database_read_performed,
        "golden_record_count": len(records),
        "rejected_golden_record_count": rejected_count,
        "input_prediction_count": len(predictions),
        "matured_prediction_count": matured_count,
        "reconciled_prediction_count": reconciled_count,
        "pending_prediction_count": counts[PENDING],
        "missing_actual_count": counts[MISSING],
        "ineligible_actual_count": counts[INELIGIBLE],
        "ambiguous_actual_count": counts[AMBIGUOUS],
        "sensor_contract_mismatch_count": (counts[CONTRACT_MISMATCH]),
        "reconciliation_coverage": (reconciled_count / matured_count if matured_count else None),
        "status_counts": dict(sorted(counts.items())),
        "error_summaries": build_error_summaries(rows),
        "rows": rows,
        "original_predictions_overwritten": False,
        "golden_observations_modified": False,
        "prospective_issuance_verified": False,
        "uncertainty_calibration_performed": False,
        "automatic_learning_performed": False,
        "models_retrained": False,
        "risk_thresholds_adapted": False,
        "landslide_outcomes_verified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["reconciliation_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Reconcile a previously generated inference report."""

    parser = argparse.ArgumentParser(description="Reconcile GeoNex C3 development forecasts")

    parser.add_argument(
        "--inference-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--snapshot",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--registry",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--golden-schema",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--as-of",
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    inference_report = json.loads(args.inference_report.read_text(encoding="utf-8-sig"))

    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))

    registry = SensorRegistry(load_sensor_registry(args.registry))

    as_of = parse_timestamp(args.as_of) if args.as_of is not None else datetime.now(UTC)

    if as_of > datetime.now(UTC):
        raise ValueError("Reconciliation cutoff cannot be in the future")

    validate_reconciliation_inputs(
        inference_report=inference_report,
        snapshot=snapshot,
        registry=registry,
        as_of=as_of,
    )

    matured = any(
        parse_timestamp(prediction["target_at"]) <= as_of
        for prediction in inference_report["predictions"]
    )

    engine = None

    reader = None

    try:
        if matured:
            engine = create_database_engine()

            reader = GoldenDBReader(
                engine,
                load_golden_schema(args.golden_schema),
            )

        report = build_operational_reconciliation(
            inference_report=inference_report,
            snapshot=snapshot,
            registry=registry,
            reader=reader,
            as_of=as_of,
        )

    finally:
        if engine is not None:
            engine.dispose()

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
            "rows",
            "error_summaries",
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

    print(f"Operational reconciliation report: {args.output}")


if __name__ == "__main__":
    main()
