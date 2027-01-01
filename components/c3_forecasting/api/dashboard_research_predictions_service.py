"""Read and analyze archived independent test prediction records."""

from __future__ import annotations

import gzip
import io
import json
import math
from datetime import date, datetime
from pathlib import Path
from statistics import fmean

from components.c3_forecasting.api.dashboard_research_service import (
    MAX_PREDICTION_BYTES,
    find_latest_evaluated_run,
    load_independent_evidence,
    load_research_root,
    read_artifact,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
)

SERVICE_VERSION = "c3-research-predictions-1.0.0"

MAX_PAGE_SIZE = 500

MAX_ARCHIVE_RECORDS = 100_000

MAX_RECORD_BYTES = 64 * 1024


def optional_number(value) -> float | None:

    if value is None:
        return None

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DashboardIntegrityError("Invalid prediction numeric value")

    return float(value)


def parse_time(value: str) -> datetime:

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DashboardIntegrityError("Prediction timestamp must be timezone-aware")

    return parsed


def calculate_metrics(records: list[dict]) -> dict:
    """Calculate error metrics from the complete filtered window."""

    errors = []

    matched_model_errors = []

    matched_baseline_errors = []

    for record in records:
        actual = record["actual_value"]

        predicted = record["predicted_value"]

        baseline = record["persistence_prediction"]

        if actual is None or predicted is None:
            continue

        error = predicted - actual

        errors.append(error)

        if baseline is not None:
            matched_model_errors.append(abs(error))

            matched_baseline_errors.append(abs(baseline - actual))

    matched_model_mae = fmean(matched_model_errors) if matched_model_errors else None

    matched_baseline_mae = fmean(matched_baseline_errors) if matched_baseline_errors else None

    improvement = None

    if (
        matched_model_mae is not None
        and matched_baseline_mae is not None
        and matched_baseline_mae > 0
    ):
        improvement = (matched_baseline_mae - matched_model_mae) / matched_baseline_mae * 100

    return {
        "archived_record_count": len(records),
        "scored_record_count": len(errors),
        "unscored_record_count": (len(records) - len(errors)),
        "archived_record_coverage": (len(errors) / len(records) if records else None),
        "mae": (fmean(abs(error) for error in errors) if errors else None),
        "rmse": (math.sqrt(fmean(error**2 for error in errors)) if errors else None),
        "bias": (fmean(errors) if errors else None),
        "matched_baseline_count": len(matched_baseline_errors),
        "matched_model_mae": matched_model_mae,
        "matched_persistence_mae": matched_baseline_mae,
        "matched_persistence_improvement_percent": improvement,
    }


def read_prediction_records(
    raw: bytes,
    *,
    sensor_instance_id: str,
    zone_id: str,
    canonical_unit: str,
    horizon_seconds: int,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[list[dict], int]:
    """Read a bounded archive and select one compatible group."""

    records = []

    seen = set()

    archive_record_count = 0

    with gzip.GzipFile(
        fileobj=io.BytesIO(raw),
        mode="rb",
    ) as handle:
        while True:
            line = handle.readline(MAX_RECORD_BYTES + 1)

            if not line:
                break

            if len(line) > MAX_RECORD_BYTES:
                raise DashboardIntegrityError("Prediction record exceeds size limit")

            if not line.strip():
                continue

            archive_record_count += 1

            if archive_record_count > MAX_ARCHIVE_RECORDS:
                raise DashboardIntegrityError("Prediction archive exceeds record limit")

            record = json.loads(line)

            if not isinstance(record, dict):
                raise DashboardIntegrityError("Invalid archived prediction record")

            if record.get("partition") != "TEST":
                raise DashboardIntegrityError("Non-test prediction record rejected")

            if record.get("production_approval") is not False:
                raise DashboardIntegrityError("Unexpected forecast authorization")

            if (
                record.get("sensor_instance_id") != sensor_instance_id
                or record.get("zone_id") != zone_id
                or record.get("horizon_seconds") != horizon_seconds
            ):
                continue

            if record.get("canonical_unit") != canonical_unit:
                raise DashboardIntegrityError("Archived prediction unit mismatch")

            origin = parse_time(record["forecast_origin"])

            target = parse_time(record["target_at"])

            if (target - origin).total_seconds() != horizon_seconds:
                raise DashboardIntegrityError("Archived prediction horizon mismatch")

            if start_date is not None and target.date() < start_date:
                continue

            if end_date is not None and target.date() > end_date:
                continue

            row_id = record["row_id"]

            if row_id in seen:
                raise DashboardIntegrityError("Duplicate archived prediction")

            seen.add(row_id)

            actual = optional_number(record.get("actual_value"))

            predicted = optional_number(record.get("predicted_value"))

            persistence = optional_number(record.get("persistence_prediction"))

            error = predicted - actual if predicted is not None and actual is not None else None

            records.append(
                {
                    "row_id": row_id,
                    "forecast_origin": record["forecast_origin"],
                    "target_at": record["target_at"],
                    "actual_available_at": record.get("actual_available_at"),
                    "actual_observation_id": record.get("actual_observation_id"),
                    "sensor_instance_id": sensor_instance_id,
                    "zone_id": zone_id,
                    "family": record.get("family"),
                    "canonical_unit": canonical_unit,
                    "horizon_seconds": horizon_seconds,
                    "selected_strategy": record.get("selected_strategy"),
                    "selected_model": record.get("selected_model"),
                    "actual_value": actual,
                    "predicted_value": predicted,
                    "persistence_prediction": persistence,
                    "archived_prediction_error": optional_number(record.get("prediction_error")),
                    "signed_error": error,
                    "absolute_error": (abs(error) if error is not None else None),
                    "scored": error is not None,
                    "production_approval": False,
                }
            )

    records.sort(
        key=lambda item: (
            parse_time(item["target_at"]),
            item["row_id"],
        )
    )

    return records, archive_record_count


def build_prediction_page(
    *,
    research_root: Path,
    sensor_instance_id: str,
    horizon_seconds: int,
    run_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 300,
    offset: int = 0,
) -> dict:

    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError("Invalid prediction page size")

    if offset < 0:
        raise ValueError("Invalid prediction page offset")

    if horizon_seconds <= 0:
        raise ValueError("Invalid forecast horizon")

    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("Invalid prediction date range")

    result = {
        "service_version": SERVICE_VERSION,
        "status": "NO_EVALUATED_RESEARCH_RUN",
        "source_origin": "EXTERNAL",
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "partition": "TEST",
        "run_id": None,
        "sensor_instance_id": sensor_instance_id,
        "horizon_seconds": horizon_seconds,
        "start_date": (start_date.isoformat() if start_date is not None else None),
        "end_date": (end_date.isoformat() if end_date is not None else None),
        "zone_id": None,
        "canonical_unit": None,
        "archive_record_count": None,
        "independent_test_target_count": None,
        "metrics": None,
        "limit": limit,
        "offset": offset,
        "total_matching_records": 0,
        "returned_record_count": 0,
        "has_more": False,
        "records": [],
        "artifact_consistency_verified": False,
        "new_forecasts_generated": False,
        "models_retrained": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    directory = find_latest_evaluated_run(research_root)

    if directory is None:
        return result

    if run_id is not None and directory.name != run_id:
        raise DashboardIntegrityError("Research run changed; reload the dashboard")

    result["run_id"] = directory.name

    capability, test, _, identity = load_independent_evidence(directory)

    sensors = [
        sensor
        for sensor in capability["sensors"]
        if (sensor["sensor_instance_id"] == sensor_instance_id)
    ]

    if len(sensors) > 1:
        raise DashboardIntegrityError("Ambiguous research sensor identity")

    if not sensors:
        result["status"] = "NO_MATCHING_SENSOR"

        return result

    sensor = sensors[0]

    if horizon_seconds not in sensor["planned_horizons_seconds"]:
        result["status"] = "UNSUPPORTED_HORIZON"

        return result

    raw, prediction_sha256 = read_artifact(
        directory,
        "independent_test/independent_test_predictions.jsonl.gz",
        expected_sha256=identity["test_prediction_sha256"],
        maximum_bytes=MAX_PREDICTION_BYTES,
    )

    records, archive_count = read_prediction_records(
        raw,
        sensor_instance_id=sensor_instance_id,
        zone_id=sensor["zone_id"],
        canonical_unit=sensor["canonical_unit"],
        horizon_seconds=horizon_seconds,
        start_date=start_date,
        end_date=end_date,
    )

    # Calculate metrics before pagination.

    metrics = calculate_metrics(records)

    page = records[offset : offset + limit]

    result.update(
        {
            "status": ("RESEARCH_PREDICTIONS_AVAILABLE" if records else "NO_MATCHING_PREDICTIONS"),
            "zone_id": sensor["zone_id"],
            "canonical_unit": sensor["canonical_unit"],
            "archive_record_count": archive_count,
            "independent_test_target_count": test["total_test_targets"],
            "metrics": metrics,
            "prediction_sha256": prediction_sha256,
            "total_matching_records": len(records),
            "returned_record_count": len(page),
            "has_more": (offset + len(page) < len(records)),
            "records": page,
            "artifact_consistency_verified": True,
        }
    )

    return result


def get_dashboard_research_predictions(
    *,
    sensor_instance_id: str,
    horizon_seconds: int,
    run_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 300,
    offset: int = 0,
) -> dict:

    return build_prediction_page(
        research_root=load_research_root(),
        sensor_instance_id=sensor_instance_id,
        horizon_seconds=horizon_seconds,
        run_id=run_id,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        offset=offset,
    )
