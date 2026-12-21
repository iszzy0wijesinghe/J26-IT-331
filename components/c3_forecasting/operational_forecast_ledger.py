"""Persistent local development forecast issuance ledger for C3."""

import argparse
import json
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
    parse_timestamp,
    require_finite_number,
    require_positive_integer,
    verify_inference_report,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

LEDGER_VERSION = "operational-forecast-ledger-1.0.0"

REVIEW_VERSION = "operational-issuance-review-1.0.0"

DEFAULT_MINIMUM_LEAD_SECONDS = 60

DATABASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS inference_reports (
    report_sha256 TEXT PRIMARY KEY,
    report_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forecast_issuances (
    prediction_id TEXT PRIMARY KEY,
    inference_report_sha256 TEXT NOT NULL,
    receipt_sha256 TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    FOREIGN KEY (inference_report_sha256)
        REFERENCES inference_reports(report_sha256)
);

CREATE TRIGGER IF NOT EXISTS prevent_inference_update
BEFORE UPDATE ON inference_reports
BEGIN
    SELECT RAISE(ABORT, 'Inference reports are append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_inference_delete
BEFORE DELETE ON inference_reports
BEGIN
    SELECT RAISE(ABORT, 'Inference reports are append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_issuance_update
BEFORE UPDATE ON forecast_issuances
BEGIN
    SELECT RAISE(ABORT, 'Forecast issuances are append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_issuance_delete
BEFORE DELETE ON forecast_issuances
BEGIN
    SELECT RAISE(ABORT, 'Forecast issuances are append-only');
END;
"""


def utc_now() -> datetime:
    """Read the current local system clock in UTC."""

    return datetime.now(UTC)


def canonical_json(document: dict) -> str:
    """Serialize a document deterministically."""

    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def verify_document(
    document: dict,
    checksum_field: str,
) -> None:
    """Verify a checksum-protected document."""

    payload = {key: value for key, value in document.items() if key != checksum_field}

    if document.get(checksum_field) != canonical_sha256(payload):
        raise ValueError(f"Document checksum mismatch: {checksum_field}")


def initialize_ledger(
    ledger_path: str | Path,
) -> None:
    """Initialize persistent local issuance storage."""

    path = Path(ledger_path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")

        connection.executescript(DATABASE_SCHEMA)

        connection.commit()


def build_issuance_receipt(
    *,
    prediction: dict,
    inference_report_sha256: str,
    issued_at: datetime,
    minimum_lead_seconds: int,
) -> dict:
    """Construct an identified local forecast issuance receipt."""

    target_at = parse_timestamp(prediction["target_at"])

    forecast_origin = parse_timestamp(prediction["forecast_origin"])

    if issued_at < forecast_origin:
        raise ValueError("Issuance time precedes forecast origin")

    remaining_seconds = (target_at - issued_at).total_seconds()

    if remaining_seconds < minimum_lead_seconds:
        raise ValueError("Forecast target has insufficient remaining lead time")

    receipt = {
        "ledger_version": LEDGER_VERSION,
        "status": "LOCAL_FORECAST_ISSUANCE_RECORDED",
        "prediction_id": prediction["prediction_id"],
        "prediction_sha256": canonical_sha256(prediction),
        "parent_inference_report_sha256": (inference_report_sha256),
        "snapshot_sha256": prediction["snapshot_sha256"],
        "source_origin": prediction["source_origin"],
        "zone_id": prediction["zone_id"],
        "sensor_instance_id": prediction["sensor_instance_id"],
        "model_id": prediction["model_id"],
        "model_artifact_sha256": (prediction["model_artifact_sha256"]),
        "forecast_origin": prediction["forecast_origin"],
        "target_at": prediction["target_at"],
        "horizon_seconds": prediction["horizon_seconds"],
        "issued_at": issued_at.astimezone(UTC).isoformat(),
        "remaining_lead_seconds": remaining_seconds,
        "minimum_lead_seconds": minimum_lead_seconds,
        "time_authority": "LOCAL_SYSTEM_CLOCK",
        "externally_trusted_timestamp": False,
        "prediction": prediction,
        "development_only": True,
        "production_approval": False,
    }

    receipt["receipt_sha256"] = canonical_sha256(receipt)

    return receipt


def verify_issuance_receipt(
    receipt: dict,
) -> None:
    """Verify receipt integrity and temporal consistency."""

    verify_document(
        receipt,
        "receipt_sha256",
    )

    if receipt["ledger_version"] != LEDGER_VERSION:
        raise ValueError("Unsupported ledger receipt version")

    if receipt["status"] != "LOCAL_FORECAST_ISSUANCE_RECORDED":
        raise ValueError("Invalid issuance status")

    if receipt.get("development_only") is not True:
        raise ValueError("Expected development issuance")

    if receipt.get("production_approval") is not False:
        raise ValueError("Unexpected production authorization")

    if receipt.get("time_authority") != "LOCAL_SYSTEM_CLOCK":
        raise ValueError("Unsupported issuance time authority")

    if receipt.get("externally_trusted_timestamp") is not False:
        raise ValueError("Unsupported external timestamp claim")

    prediction = receipt["prediction"]

    if canonical_sha256(prediction) != receipt["prediction_sha256"]:
        raise ValueError("Issued prediction checksum mismatch")

    for field in (
        "prediction_id",
        "snapshot_sha256",
        "source_origin",
        "zone_id",
        "sensor_instance_id",
        "model_id",
        "model_artifact_sha256",
        "forecast_origin",
        "target_at",
        "horizon_seconds",
    ):
        if receipt[field] != prediction[field]:
            raise ValueError(f"Issuance identity mismatch: {field}")

    issued_at = parse_timestamp(receipt["issued_at"])

    origin = parse_timestamp(receipt["forecast_origin"])

    target = parse_timestamp(receipt["target_at"])

    minimum_lead = require_positive_integer(
        receipt["minimum_lead_seconds"],
        "Minimum issuance lead time",
    )

    remaining = (target - issued_at).total_seconds()

    if issued_at < origin or remaining < minimum_lead:
        raise ValueError("Invalid prospective issuance interval")

    if not math.isclose(
        remaining,
        receipt["remaining_lead_seconds"],
        rel_tol=1e-9,
        abs_tol=1e-6,
    ):
        raise ValueError("Issuance lead time mismatch")


def load_stored_receipt(
    connection: sqlite3.Connection,
    prediction_id: str,
) -> dict | None:
    """Load a receipt and check its linked original inference report."""

    row = connection.execute(
        """
        SELECT
            issuance.inference_report_sha256,
            issuance.receipt_sha256,
            issuance.receipt_json,
            report.report_json
        FROM forecast_issuances AS issuance
        JOIN inference_reports AS report
            ON report.report_sha256 =
               issuance.inference_report_sha256
        WHERE issuance.prediction_id = ?
        """,
        (prediction_id,),
    ).fetchone()

    if row is None:
        return None

    parent_sha256 = row[0]

    recorded_receipt_sha256 = row[1]

    receipt = json.loads(row[2])

    parent = json.loads(row[3])

    verify_issuance_receipt(receipt)

    verify_inference_report(parent)

    if receipt["prediction_id"] != prediction_id:
        raise ValueError("Ledger prediction identity mismatch")

    if receipt["receipt_sha256"] != recorded_receipt_sha256:
        raise ValueError("Ledger receipt storage checksum mismatch")

    if (
        receipt["parent_inference_report_sha256"] != parent_sha256
        or parent["inference_report_sha256"] != parent_sha256
    ):
        raise ValueError("Ledger parent report mismatch")

    matching = [
        prediction
        for prediction in parent["predictions"]
        if prediction["prediction_id"] == prediction_id
    ]

    if len(matching) != 1:
        raise ValueError("Issued prediction missing from parent")

    if matching[0] != receipt["prediction"]:
        raise ValueError("Original issued prediction differs")

    return receipt


def record_forecasts(
    *,
    inference_report: dict,
    ledger_path: str | Path,
    minimum_lead_seconds: int = DEFAULT_MINIMUM_LEAD_SECONDS,
) -> dict:
    """Record development forecasts before their target times."""

    build_operational_forecast_timeline(inference_report)

    require_positive_integer(
        minimum_lead_seconds,
        "Minimum lead time",
    )

    origin = parse_timestamp(inference_report["forecast_origin"])

    report_hash = inference_report["inference_report_sha256"]

    initialize_ledger(ledger_path)

    decisions = []

    with closing(
        sqlite3.connect(
            ledger_path,
            timeout=30,
        )
    ) as connection:
        connection.execute("PRAGMA foreign_keys = ON")

        with connection:
            connection.execute("BEGIN IMMEDIATE")

            if origin > utc_now():
                raise ValueError("Forecast origin is in the future")

            existing_parent = connection.execute(
                """
                SELECT report_json
                FROM inference_reports
                WHERE report_sha256 = ?
                """,
                (report_hash,),
            ).fetchone()

            if existing_parent is None:
                connection.execute(
                    """
                    INSERT INTO inference_reports (
                        report_sha256,
                        report_json
                    )
                    VALUES (?, ?)
                    """,
                    (
                        report_hash,
                        canonical_json(inference_report),
                    ),
                )

            elif json.loads(existing_parent[0]) != inference_report:
                raise ValueError("Stored inference report differs")

            for prediction in inference_report["predictions"]:
                prediction_id = prediction["prediction_id"]

                existing = load_stored_receipt(
                    connection,
                    prediction_id,
                )

                if existing is not None:
                    if (
                        existing["prediction"] != prediction
                        or existing["parent_inference_report_sha256"] != report_hash
                    ):
                        decisions.append(
                            {
                                "prediction_id": prediction_id,
                                "status": "ISSUANCE_IDENTITY_CONFLICT",
                                "receipt_sha256": None,
                            }
                        )

                        continue

                    decisions.append(
                        {
                            "prediction_id": prediction_id,
                            "status": "ALREADY_RECORDED",
                            "receipt_sha256": (existing["receipt_sha256"]),
                        }
                    )

                    continue

                try:
                    receipt = build_issuance_receipt(
                        prediction=prediction,
                        inference_report_sha256=report_hash,
                        issued_at=utc_now(),
                        minimum_lead_seconds=minimum_lead_seconds,
                    )

                except ValueError as error:
                    decisions.append(
                        {
                            "prediction_id": prediction_id,
                            "status": "ISSUANCE_REJECTED",
                            "reason": str(error),
                            "receipt_sha256": None,
                        }
                    )

                    continue

                connection.execute(
                    """
                    INSERT INTO forecast_issuances (
                        prediction_id,
                        inference_report_sha256,
                        receipt_sha256,
                        receipt_json
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        prediction_id,
                        report_hash,
                        receipt["receipt_sha256"],
                        canonical_json(receipt),
                    ),
                )

                decisions.append(
                    {
                        "prediction_id": prediction_id,
                        "status": "RECORDED",
                        "receipt_sha256": (receipt["receipt_sha256"]),
                    }
                )

    recorded_count = sum(decision["status"] == "RECORDED" for decision in decisions)

    existing_count = sum(decision["status"] == "ALREADY_RECORDED" for decision in decisions)

    rejected_count = len(decisions) - recorded_count - existing_count

    if not decisions:
        status = "NO_FORECASTS_TO_ISSUE"

    elif recorded_count + existing_count == 0:
        status = "NO_ELIGIBLE_PROSPECTIVE_FORECASTS"

    elif rejected_count:
        status = "PARTIAL_LOCAL_ISSUANCE"

    else:
        status = "LOCAL_ISSUANCE_COMPLETED"

    report = {
        "ledger_version": LEDGER_VERSION,
        "status": status,
        "source_origin": inference_report["source_origin"],
        "parent_inference_report_sha256": report_hash,
        "input_prediction_count": len(decisions),
        "newly_recorded_count": recorded_count,
        "already_recorded_count": existing_count,
        "rejected_issuance_count": rejected_count,
        "minimum_lead_seconds": minimum_lead_seconds,
        "time_authority": "LOCAL_SYSTEM_CLOCK",
        "externally_trusted_timestamp": False,
        "decisions": decisions,
        "automatic_learning_performed": False,
        "production_approval": False,
    }

    report["issuance_report_sha256"] = canonical_sha256(report)

    return report


def verify_reconciled_row(
    *,
    row: dict,
    receipt: dict,
    reconciliation_report: dict,
) -> None:
    """Verify local prospective evidence against an issued forecast."""

    if (
        receipt["parent_inference_report_sha256"]
        != reconciliation_report["parent_inference_report_sha256"]
    ):
        raise ValueError("Reconciliation parent differs from issuance")

    if receipt["snapshot_sha256"] != reconciliation_report["snapshot_sha256"]:
        raise ValueError("Reconciliation snapshot differs from issuance")

    prediction = receipt["prediction"]

    for field in (
        "prediction_id",
        "source_origin",
        "zone_id",
        "sensor_instance_id",
        "family",
        "canonical_unit",
        "calibration_version",
        "model_id",
        "model_name",
        "model_artifact_sha256",
        "model_contract_sha256",
        "registration_receipt_sha256",
        "snapshot_sha256",
        "forecast_origin",
        "target_at",
        "horizon_seconds",
        "predicted_value",
        "persistence_value",
    ):
        if row.get(field) != prediction.get(field):
            raise ValueError(f"Reconciled forecast identity mismatch: {field}")

    if row.get("actual_reconciled") is not True or row.get("actual_evidence_verified") is not True:
        raise ValueError("Actual observation not verified")

    if row.get("status") != "RECONCILED_VERIFIED_ACTUAL":
        raise ValueError("Unsupported reconciliation status")

    if row.get("actual_is_estimated") is not False:
        raise ValueError("Estimated actual excluded")

    if row.get("c2_recovery_event_id") is not None:
        raise ValueError("Recovered substitute excluded")

    if row.get("actual_trust_label") != "TRUSTED":
        raise ValueError("Untrusted actual observation")

    if row.get("actual_credibility_label") not in {
        "CLEAN",
        "VALID_EVENT",
    }:
        raise ValueError("Actual credibility is ineligible")

    for field in (
        "actual_event_id",
        "actual_observation_id",
        "c4_assessment_id",
        "c1_assessment_id",
    ):
        value = row.get(field)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Missing actual evidence identity: {field}")

    issued_at = parse_timestamp(receipt["issued_at"])

    target = parse_timestamp(row["target_at"])

    observed_at = parse_timestamp(row["actual_observed_at"])

    available_at = parse_timestamp(row["actual_available_at"])

    stored_at = parse_timestamp(row["actual_stored_at"])

    cutoff = parse_timestamp(reconciliation_report["reconciled_as_of"])

    if not (
        issued_at < target
        and observed_at == target
        and observed_at <= available_at <= cutoff
        and observed_at <= stored_at <= cutoff
    ):
        raise ValueError("Actual timing is inconsistent with issuance")

    if cutoff > utc_now():
        raise ValueError("Reconciliation cutoff is in the future")

    predicted = require_finite_number(
        row["predicted_value"],
        "Predicted value",
    )

    actual = require_finite_number(
        row["actual_value"],
        "Actual value",
    )

    signed_error = actual - predicted

    expected_errors = {
        "signed_error": signed_error,
        "absolute_error": abs(signed_error),
        "squared_error": signed_error**2,
    }

    for field, expected in expected_errors.items():
        recorded = require_finite_number(
            row[field],
            field,
        )

        if not math.isclose(
            recorded,
            expected,
            rel_tol=1e-9,
            abs_tol=1e-12,
        ):
            raise ValueError(f"Reconciliation error mismatch: {field}")


def review_reconciliation(
    *,
    reconciliation_report: dict,
    ledger_path: str | Path,
) -> dict:
    """Review reconciled errors against locally recorded issuance."""

    verify_document(
        reconciliation_report,
        "reconciliation_sha256",
    )

    if (
        reconciliation_report["reconciliation_version"]
        != "operational-forecast-reconciliation-1.0.0"
    ):
        raise ValueError("Unsupported reconciliation version")

    for field in (
        "production_approval",
        "automatic_learning_performed",
        "automatic_warning_authorized",
    ):
        if reconciliation_report.get(field) is not False:
            raise ValueError(f"Unexpected authorization: {field}")

    rows = reconciliation_report["rows"]

    if len(rows) != reconciliation_report["input_prediction_count"]:
        raise ValueError("Reconciliation row count mismatch")

    prediction_ids = [row["prediction_id"] for row in rows]

    if len(prediction_ids) != len(set(prediction_ids)):
        raise ValueError("Duplicate reconciliation prediction")

    path = Path(ledger_path).resolve()

    if not path.is_file():
        raise FileNotFoundError("Local issuance ledger not found")

    reviewed = []

    with closing(
        sqlite3.connect(
            path.as_uri() + "?mode=ro",
            uri=True,
        )
    ) as connection:
        for row in rows:
            decision = {
                "prediction_id": row["prediction_id"],
                "local_issuance_verified": False,
                "externally_trusted_timestamp": False,
                "eligible_for_development_calibration": False,
                "receipt_sha256": None,
                "reconciliation_row": row,
            }

            try:
                if row.get("actual_reconciled") is not True:
                    raise ValueError("Actual observation unresolved")

                if reconciliation_report["rejected_golden_record_count"]:
                    raise ValueError("Reconciliation contains rejected Golden evidence")

                receipt = load_stored_receipt(
                    connection,
                    row["prediction_id"],
                )

                if receipt is None:
                    raise ValueError("No recorded prospective issuance")

                verify_reconciled_row(
                    row=row,
                    receipt=receipt,
                    reconciliation_report=reconciliation_report,
                )

                decision.update(
                    {
                        "status": "LOCAL_PROSPECTIVE_EVIDENCE",
                        "local_issuance_verified": True,
                        "eligible_for_development_calibration": True,
                        "receipt_sha256": receipt["receipt_sha256"],
                        "issued_at": receipt["issued_at"],
                    }
                )

            except (
                ValueError,
                KeyError,
                TypeError,
                ArithmeticError,
            ) as error:
                decision["status"] = "CALIBRATION_EVIDENCE_EXCLUDED"

                decision["reason"] = str(error)

            reviewed.append(decision)

    eligible_count = sum(row["eligible_for_development_calibration"] for row in reviewed)

    if not reviewed:
        status = "NO_RECONCILIATION_EVIDENCE"

    elif not eligible_count:
        status = "NO_ELIGIBLE_LOCAL_PROSPECTIVE_EVIDENCE"

    else:
        status = "LOCAL_PROSPECTIVE_EVIDENCE_AVAILABLE"

    report = {
        "review_version": REVIEW_VERSION,
        "status": status,
        "source_origin": reconciliation_report["source_origin"],
        "parent_reconciliation_sha256": (reconciliation_report["reconciliation_sha256"]),
        "parent_inference_report_sha256": (reconciliation_report["parent_inference_report_sha256"]),
        "reviewed_prediction_count": len(reviewed),
        "eligible_development_calibration_count": eligible_count,
        "excluded_calibration_count": (len(reviewed) - eligible_count),
        "rows": reviewed,
        "externally_trusted_timestamp": False,
        "uncertainty_calibration_performed": False,
        "automatic_learning_performed": False,
        "models_retrained": False,
        "production_approval": False,
    }

    report["issuance_review_sha256"] = canonical_sha256(report)

    return report


def load_json(path: Path) -> dict:
    """Read a JSON development artifact."""

    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    """Record forecasts or review reconciled issuance evidence."""

    parser = argparse.ArgumentParser(description="GeoNex C3 local prospective forecast ledger")

    commands = parser.add_subparsers(
        dest="command",
        required=True,
    )

    record_parser = commands.add_parser("record")

    record_parser.add_argument(
        "--inference-report",
        type=Path,
        required=True,
    )

    record_parser.add_argument(
        "--ledger",
        type=Path,
        required=True,
    )

    record_parser.add_argument(
        "--minimum-lead-seconds",
        type=int,
        default=DEFAULT_MINIMUM_LEAD_SECONDS,
    )

    record_parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    review_parser = commands.add_parser("review")

    review_parser.add_argument(
        "--reconciliation-report",
        type=Path,
        required=True,
    )

    review_parser.add_argument(
        "--ledger",
        type=Path,
        required=True,
    )

    review_parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    if args.command == "record":
        report = record_forecasts(
            inference_report=load_json(args.inference_report),
            ledger_path=args.ledger,
            minimum_lead_seconds=args.minimum_lead_seconds,
        )

    else:
        report = review_reconciliation(
            reconciliation_report=load_json(args.reconciliation_report),
            ledger_path=args.ledger,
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

    summary = {key: value for key, value in report.items() if key not in ("rows", "decisions")}

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Operational forecast ledger report: {args.output}")


if __name__ == "__main__":
    main()
