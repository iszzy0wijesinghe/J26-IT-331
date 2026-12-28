"""Persistent immutable ledger for C3 landslide development forecasts."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.landslide_live_inference import (
    INFERENCE_VERSION,
)
from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.unified_forecast_timeline import (
    LANDSLIDE_AVAILABLE_STATUS,
    landslide_source_windows,
    require_text,
    utc_datetime,
)

LEDGER_VERSION = "landslide-forecast-ledger-1.0.0"

LEDGER_SCHEMA_VERSION = 1

DEFAULT_LEDGER_PATH = Path("data/processed/c3/landslide_forecasts.sqlite3")


def encode_json(document: dict) -> str:
    """Serialize a document without non-finite numeric values."""

    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def forecast_identity(
    window: dict,
) -> dict:
    """Build a stable identity for one exact model forecast."""

    return {
        "source_origin": window["source_origin"],
        "snapshot_sha256": window["snapshot_sha256"],
        "zone_id": window["zone_id"],
        "forecast_origin": parse_timestamp(window["forecast_origin"]).isoformat(),
        "target_at": parse_timestamp(window["target_at"]).isoformat(),
        "horizon_seconds": window["horizon_seconds"],
        "group_id": window["group_id"],
        "model": window["model"],
        "artifact_sha256": window["artifact_sha256"],
        "manifest_sha256": window["manifest_sha256"],
        "calibration_sha256": window["calibration_sha256"],
        "group_evaluation_sha256": window["group_evaluation_sha256"],
    }


def calculate_forecast_id(
    window: dict,
) -> str:
    """Calculate the stable ledger identity."""

    return canonical_sha256(forecast_identity(window))


def verify_inference_report(
    report: dict,
) -> list[dict]:
    """Validate an inference document before recording its forecasts."""

    verify_document(
        report,
        "inference_report_sha256",
    )

    if report["inference_version"] != INFERENCE_VERSION:
        raise ValueError("Unsupported landslide inference version")

    for field in (
        "source_origin",
        "snapshot_sha256",
        "parent_evaluation_report_sha256",
    ):
        require_text(
            report[field],
            field,
        )

    for field in (
        "field_probability_verified",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if report.get(field) is not False:
            raise ValueError(f"Unsupported inference authorization: {field}")

    origin = parse_timestamp(report["forecast_origin"])

    inference_as_of = parse_timestamp(report["inference_as_of"])

    if inference_as_of < origin:
        raise ValueError("Inference cutoff precedes forecast origin")

    return landslide_source_windows(report)


def initialize_schema(
    connection: sqlite3.Connection,
) -> None:
    """Initialize or validate the dedicated SQLite ledger schema."""

    version = connection.execute("PRAGMA user_version").fetchone()[0]

    if version not in (
        0,
        LEDGER_SCHEMA_VERSION,
    ):
        raise ValueError(f"Unsupported landslide ledger schema: {version}")

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS inference_reports (
            report_sha256 TEXT PRIMARY KEY,
            source_origin TEXT NOT NULL,
            snapshot_sha256 TEXT NOT NULL,
            forecast_origin TEXT NOT NULL,
            inference_as_of TEXT NOT NULL,
            first_recorded_at TEXT NOT NULL,
            report_json TEXT NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS landslide_forecasts (
            forecast_id TEXT PRIMARY KEY,
            forecast_window_sha256 TEXT NOT NULL UNIQUE,
            source_origin TEXT NOT NULL,
            zone_id TEXT NOT NULL,
            snapshot_sha256 TEXT NOT NULL,
            forecast_origin TEXT NOT NULL,
            target_at TEXT NOT NULL,
            horizon_seconds INTEGER NOT NULL
                CHECK (horizon_seconds > 0),
            first_recorded_at TEXT NOT NULL,
            first_report_sha256 TEXT NOT NULL,
            forecast_json TEXT NOT NULL,

            FOREIGN KEY (first_report_sha256)
                REFERENCES inference_reports(report_sha256)
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS forecast_report_links (
            forecast_id TEXT NOT NULL,
            report_sha256 TEXT NOT NULL,

            PRIMARY KEY (
                forecast_id,
                report_sha256
            ),

            FOREIGN KEY (forecast_id)
                REFERENCES landslide_forecasts(forecast_id),

            FOREIGN KEY (report_sha256)
                REFERENCES inference_reports(report_sha256)
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS
            idx_landslide_forecast_target
        ON landslide_forecasts (
            source_origin,
            zone_id,
            target_at
        )
        """
    )

    if version == 0:
        connection.execute("PRAGMA user_version = 1")


def record_inference_report(
    *,
    ledger_path: str | Path,
    report: dict,
    recorded_at: datetime | None = None,
) -> dict:
    """Append an inference report and its valid development forecasts."""

    windows = verify_inference_report(report)

    if recorded_at is None:
        recorded_at = datetime.now(UTC)

    recorded_at = utc_datetime(recorded_at)

    inference_as_of = parse_timestamp(report["inference_as_of"])

    if recorded_at < inference_as_of:
        raise ValueError("Recording time precedes inference cutoff")

    recorded_at_text = recorded_at.isoformat()

    report_sha256 = report["inference_report_sha256"]

    available_windows = [
        window for window in windows if window["status"] == LANDSLIDE_AVAILABLE_STATUS
    ]

    ledger = Path(ledger_path)

    ledger.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    inserted_report_count = 0

    inserted_forecast_count = 0

    existing_forecast_count = 0

    inserted_link_count = 0

    new_future_review_count = 0

    new_late_forecast_count = 0

    new_full_window_prospective_count = 0

    with closing(
        sqlite3.connect(
            ledger,
            timeout=30.0,
        )
    ) as connection:
        connection.row_factory = sqlite3.Row

        connection.execute("PRAGMA foreign_keys = ON")

        with connection:
            connection.execute("BEGIN IMMEDIATE")

            initialize_schema(connection)

            existing_report = connection.execute(
                """
                SELECT
                    report_json,
                    first_recorded_at
                FROM inference_reports
                WHERE report_sha256 = ?
                """,
                (report_sha256,),
            ).fetchone()

            if existing_report is None:
                connection.execute(
                    """
                    INSERT INTO inference_reports (
                        report_sha256,
                        source_origin,
                        snapshot_sha256,
                        forecast_origin,
                        inference_as_of,
                        first_recorded_at,
                        report_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        report_sha256,
                        report["source_origin"],
                        report["snapshot_sha256"],
                        parse_timestamp(report["forecast_origin"]).isoformat(),
                        inference_as_of.isoformat(),
                        recorded_at_text,
                        encode_json(report),
                    ),
                )

                inserted_report_count = 1

            else:
                stored_report = json.loads(existing_report["report_json"])

                verify_document(
                    stored_report,
                    "inference_report_sha256",
                )

                if stored_report != report:
                    raise ValueError("Conflicting existing inference report")

                if recorded_at < parse_timestamp(existing_report["first_recorded_at"]):
                    raise ValueError("Cannot backdate an existing inference report")

            for window in available_windows:
                forecast_id = calculate_forecast_id(window)

                window_sha256 = window["forecast_window_sha256"]

                origin = parse_timestamp(window["forecast_origin"])

                target = parse_timestamp(window["target_at"])

                existing_forecast = connection.execute(
                    """
                    SELECT
                        forecast_window_sha256,
                        forecast_json,
                        first_recorded_at
                    FROM landslide_forecasts
                    WHERE forecast_id = ?
                    """,
                    (forecast_id,),
                ).fetchone()

                if existing_forecast is None:
                    connection.execute(
                        """
                        INSERT INTO landslide_forecasts (
                            forecast_id,
                            forecast_window_sha256,
                            source_origin,
                            zone_id,
                            snapshot_sha256,
                            forecast_origin,
                            target_at,
                            horizon_seconds,
                            first_recorded_at,
                            first_report_sha256,
                            forecast_json
                        )
                        VALUES (
                            ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?
                        )
                        """,
                        (
                            forecast_id,
                            window_sha256,
                            window["source_origin"],
                            window["zone_id"],
                            window["snapshot_sha256"],
                            origin.isoformat(),
                            target.isoformat(),
                            window["horizon_seconds"],
                            recorded_at_text,
                            report_sha256,
                            encode_json(window),
                        ),
                    )

                    inserted_forecast_count += 1

                    if recorded_at < target:
                        new_future_review_count += 1

                    else:
                        new_late_forecast_count += 1

                    if recorded_at <= origin:
                        new_full_window_prospective_count += 1

                else:
                    stored_window = json.loads(existing_forecast["forecast_json"])

                    verify_document(
                        stored_window,
                        "forecast_window_sha256",
                    )

                    if (
                        existing_forecast["forecast_window_sha256"] != window_sha256
                        or stored_window != window
                    ):
                        raise ValueError("Conflicting immutable landslide forecast")

                    if recorded_at < parse_timestamp(existing_forecast["first_recorded_at"]):
                        raise ValueError("Cannot backdate an existing landslide forecast")

                    existing_forecast_count += 1

                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO forecast_report_links (
                        forecast_id,
                        report_sha256
                    )
                    VALUES (?, ?)
                    """,
                    (
                        forecast_id,
                        report_sha256,
                    ),
                )

                inserted_link_count += cursor.rowcount

            total_report_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM inference_reports
                """
            ).fetchone()[0]

            total_forecast_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM landslide_forecasts
                """
            ).fetchone()[0]

            total_link_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM forecast_report_links
                """
            ).fetchone()[0]

    if inserted_forecast_count:
        status = "FORECASTS_RECORDED"

    elif not available_windows:
        status = "NO_AVAILABLE_FORECASTS_TO_RECORD"

    else:
        status = "NO_NEW_FORECASTS"

    summary = {
        "ledger_version": LEDGER_VERSION,
        "ledger_schema_version": LEDGER_SCHEMA_VERSION,
        "status": status,
        "source_origin": report["source_origin"],
        "snapshot_sha256": report["snapshot_sha256"],
        "forecast_origin": report["forecast_origin"],
        "inference_as_of": report["inference_as_of"],
        "recorded_at": recorded_at_text,
        "parent_inference_report_sha256": report_sha256,
        "input_window_count": len(windows),
        "available_window_count": len(available_windows),
        "unavailable_window_count": (len(windows) - len(available_windows)),
        "inserted_report_count": inserted_report_count,
        "inserted_forecast_count": inserted_forecast_count,
        "existing_forecast_count": existing_forecast_count,
        "inserted_link_count": inserted_link_count,
        "new_future_outcome_review_count": (new_future_review_count),
        "new_late_forecast_count": new_late_forecast_count,
        "new_full_window_prospective_count": (new_full_window_prospective_count),
        "total_report_count": total_report_count,
        "total_forecast_count": total_forecast_count,
        "total_link_count": total_link_count,
        "ledger_path": str(ledger),
        "original_forecasts_modified": False,
        "outcome_reconciliation_performed": False,
        "automatic_retraining_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    summary["ledger_report_sha256"] = canonical_sha256(summary)

    return summary


def load_ledger_forecasts(
    *,
    ledger_path: str | Path,
    source_origin: str | None = None,
) -> list[dict]:
    """Read and verify stored forecasts for future reconciliation."""

    path = Path(ledger_path)

    if not path.is_file():
        raise FileNotFoundError(path)

    results = []

    verified_reports = {}

    # Open using SQLite read-only mode.

    uri = path.resolve().as_uri() + "?mode=ro"

    with closing(
        sqlite3.connect(
            uri,
            uri=True,
            timeout=30.0,
        )
    ) as connection:
        connection.row_factory = sqlite3.Row

        version = connection.execute("PRAGMA user_version").fetchone()[0]

        if version != LEDGER_SCHEMA_VERSION:
            raise ValueError("Unsupported landslide ledger schema")

        query = """
            SELECT
                forecasts.*,
                reports.report_json AS parent_report_json,
                reports.first_recorded_at
                    AS parent_report_recorded_at
            FROM landslide_forecasts AS forecasts
            LEFT JOIN inference_reports AS reports
                ON forecasts.first_report_sha256
                    = reports.report_sha256
        """

        parameters = ()

        if source_origin is not None:
            require_text(
                source_origin,
                "source_origin",
            )

            query += """
                WHERE forecasts.source_origin = ?
            """

            parameters = (source_origin,)

        query += """
            ORDER BY
                forecasts.target_at,
                forecasts.zone_id,
                forecasts.forecast_id
        """

        rows = connection.execute(
            query,
            parameters,
        ).fetchall()

        for row in rows:
            window = json.loads(row["forecast_json"])

            verify_document(
                window,
                "forecast_window_sha256",
            )

            if window["forecast_window_sha256"] != row["forecast_window_sha256"]:
                raise ValueError("Ledger forecast checksum mismatch")

            if calculate_forecast_id(window) != row["forecast_id"]:
                raise ValueError("Ledger forecast identity mismatch")

            for field in (
                "source_origin",
                "zone_id",
                "snapshot_sha256",
                "horizon_seconds",
            ):
                if window[field] != row[field]:
                    raise ValueError(f"Ledger forecast field mismatch: {field}")

            for field in (
                "forecast_origin",
                "target_at",
            ):
                if parse_timestamp(window[field]) != parse_timestamp(row[field]):
                    raise ValueError(f"Ledger forecast timestamp mismatch: {field}")

            parent_sha256 = row["first_report_sha256"]

            if row["parent_report_json"] is None:
                raise ValueError("Ledger parent inference report missing")

            if parent_sha256 not in verified_reports:
                parent = json.loads(row["parent_report_json"])

                windows = verify_inference_report(parent)

                if parent["inference_report_sha256"] != parent_sha256:
                    raise ValueError("Ledger parent report checksum mismatch")

                verified_reports[parent_sha256] = (
                    parent,
                    {
                        item["forecast_window_sha256"]: item
                        for item in windows
                        if item["status"] == LANDSLIDE_AVAILABLE_STATUS
                    },
                )

            parent, parent_windows = verified_reports[parent_sha256]

            if parent_windows.get(window["forecast_window_sha256"]) != window:
                raise ValueError("Forecast missing from original inference report")

            link_exists = connection.execute(
                """
                SELECT 1
                FROM forecast_report_links
                WHERE forecast_id = ?
                  AND report_sha256 = ?
                """,
                (
                    row["forecast_id"],
                    parent_sha256,
                ),
            ).fetchone()

            if link_exists is None:
                raise ValueError("Original forecast report link missing")

            first_recorded = parse_timestamp(row["first_recorded_at"])

            parent_recorded = parse_timestamp(row["parent_report_recorded_at"])

            inference_as_of = parse_timestamp(parent["inference_as_of"])

            if first_recorded != parent_recorded:
                raise ValueError("Forecast first recording timestamp mismatch")

            if first_recorded < inference_as_of:
                raise ValueError("Invalid forecast recording chronology")

            origin = parse_timestamp(window["forecast_origin"])

            target = parse_timestamp(window["target_at"])

            future_review_eligible = first_recorded < target

            full_window_prospective = first_recorded <= origin

            result = {
                "forecast_id": row["forecast_id"],
                "forecast_window_sha256": (window["forecast_window_sha256"]),
                "source_origin": window["source_origin"],
                "zone_id": window["zone_id"],
                "forecast_origin": origin.isoformat(),
                "target_at": target.isoformat(),
                "horizon_seconds": window["horizon_seconds"],
                "first_recorded_at": (first_recorded.isoformat()),
                "first_inference_as_of": (inference_as_of.isoformat()),
                "first_report_sha256": parent_sha256,
                "future_outcome_review_eligible": (future_review_eligible),
                "full_window_prospective_at_recording": (full_window_prospective),
                "recorded_after_target_maturity": (first_recorded >= target),
                "forecast_window": window,
                "actual_outcome_available": False,
                "outcome_reconciliation_performed": False,
                "production_approval": False,
            }

            result["ledger_entry_sha256"] = canonical_sha256(result)

            results.append(result)

    return results


def main() -> None:
    """Record a generated landslide inference report."""

    parser = argparse.ArgumentParser(description=("Record immutable C3 landslide forecasts."))

    parser.add_argument(
        "--report",
        required=True,
        help="Path to a landslide live inference report",
    )

    parser.add_argument(
        "--ledger",
        default=str(DEFAULT_LEDGER_PATH),
        help="Path to the local landslide forecast ledger",
    )

    arguments = parser.parse_args()

    report = json.loads(Path(arguments.report).read_text(encoding="utf-8-sig"))

    if not isinstance(report, dict):
        raise ValueError("Inference report must be a JSON object")

    summary = record_inference_report(
        ledger_path=arguments.ledger,
        report=report,
    )

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
