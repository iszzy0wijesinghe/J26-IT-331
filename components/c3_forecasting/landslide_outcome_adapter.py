"""Import documented landslide outcomes for C3 research."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from shared.enums import SourceOrigin

ADAPTER_VERSION = "landslide-outcome-adapter-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("landslide_outcome_config.json")

EVENT = "LANDSLIDE_EVENT"

NO_EVENT = "NO_EVENT_COVERAGE"

REQUIRED_FIELDS = (
    "record_id",
    "incident_id",
    "external_zone_id",
    "outcome_type",
    "start_at",
    "end_at",
    "verified_at",
    "available_at",
    "verification_status",
    "source_reference",
    "verification_reference",
    "coverage_scope",
)


class ZoneMapping(BaseModel):
    """Explicit mapping of an external location to a GeoNex zone."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    zone_id: str = Field(
        min_length=1,
    )

    mapping_reference: str = Field(
        min_length=1,
    )


class LandslideOutcomeConfig(BaseModel):
    """Configurable import policy for historical outcomes."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    config_version: str = Field(
        min_length=1,
    )

    catalog_id: str = Field(
        min_length=1,
    )

    source_name: str | None = None

    target_source_origin: SourceOrigin | None = None

    encoding: str = "utf-8-sig"

    delimiter: str = ","

    column_mapping: dict[str, str]

    outcome_mapping: dict[
        str,
        Literal[
            "LANDSLIDE_EVENT",
            "NO_EVENT_COVERAGE",
        ],
    ]

    verified_status_values: tuple[str, ...]

    zone_mapping: dict[
        str,
        ZoneMapping,
    ]

    @model_validator(mode="after")
    def validate_configuration(self):
        if set(self.column_mapping) != set(REQUIRED_FIELDS):
            raise ValueError("Column mapping must contain all required logical fields")

        mapped_columns = list(self.column_mapping.values())

        if any(not column.strip() for column in mapped_columns):
            raise ValueError("Mapped CSV column cannot be empty")

        if len(set(mapped_columns)) != len(mapped_columns):
            raise ValueError("Duplicate CSV column mappings")

        if len(self.delimiter) != 1:
            raise ValueError("CSV delimiter must contain one character")

        if not self.outcome_mapping:
            raise ValueError("At least one outcome mapping is required")

        if not self.verified_status_values:
            raise ValueError("At least one declared verification status is required")

        if any(not value.strip() for value in self.verified_status_values):
            raise ValueError("Empty verification status is not permitted")

        if self.source_name is not None:
            if not self.source_name.strip():
                raise ValueError("Source name cannot be blank")

        for external_zone_id, mapping in self.zone_mapping.items():
            if (
                not external_zone_id.strip()
                or not mapping.zone_id.strip()
                or not mapping.mapping_reference.strip()
            ):
                raise ValueError("Invalid zone mapping")

        return self

    @property
    def configured(self) -> bool:
        """Check whether explicit source and zone mappings exist."""

        return (
            self.source_name is not None
            and self.target_source_origin is not None
            and bool(self.zone_mapping)
        )


def load_landslide_outcome_config(
    path: str | Path | None = None,
) -> LandslideOutcomeConfig:
    config_path = DEFAULT_CONFIG_PATH if path is None else Path(path)

    return LandslideOutcomeConfig.model_validate_json(config_path.read_text(encoding="utf-8-sig"))


def parse_outcome_timestamp(
    value: str,
) -> datetime:
    """Parse explicit timezone-aware outcome timestamps."""

    if not isinstance(value, str):
        raise ValueError("Outcome timestamp must be text")

    timestamp = datetime.fromisoformat(value.strip())

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Outcome timestamp must have a timezone offset")

    return timestamp.astimezone(UTC)


def normalize_as_of(
    value: datetime,
) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Import cutoff must be timezone-aware")

    return value.astimezone(UTC)


def read_field(
    row: dict,
    config: LandslideOutcomeConfig,
    field_name: str,
    *,
    required: bool = True,
) -> str:
    """Read a mapped logical field from an external record."""

    column_name = config.column_mapping[field_name]

    value = row.get(column_name)

    if value is None:
        raise ValueError(f"Missing mapped field: {field_name}")

    value = value.strip()

    if required and not value:
        raise ValueError(f"Empty required field: {field_name}")

    return value


def normalize_outcome_record(
    row: dict,
    *,
    config: LandslideOutcomeConfig,
    as_of: datetime,
) -> dict:
    """Normalize one documented outcome without fabricating evidence."""

    if not config.configured:
        raise ValueError("Source and zone mapping configuration is incomplete")

    record_id = read_field(
        row,
        config,
        "record_id",
    )

    incident_id = read_field(
        row,
        config,
        "incident_id",
        required=False,
    )

    external_zone_id = read_field(
        row,
        config,
        "external_zone_id",
    )

    zone_mapping = config.zone_mapping.get(external_zone_id)

    if zone_mapping is None:
        raise ValueError("External zone is not mapped")

    raw_outcome = read_field(
        row,
        config,
        "outcome_type",
    )

    outcome_type = config.outcome_mapping.get(raw_outcome)

    if outcome_type is None:
        raise ValueError("Outcome type is not mapped")

    verification_status = read_field(
        row,
        config,
        "verification_status",
    )

    if verification_status not in (config.verified_status_values):
        raise ValueError("Outcome verification status is not accepted")

    source_reference = read_field(
        row,
        config,
        "source_reference",
    )

    verification_reference = read_field(
        row,
        config,
        "verification_reference",
    )

    coverage_scope = read_field(
        row,
        config,
        "coverage_scope",
        required=False,
    )

    start_at = parse_outcome_timestamp(
        read_field(
            row,
            config,
            "start_at",
        )
    )

    end_at = parse_outcome_timestamp(
        read_field(
            row,
            config,
            "end_at",
        )
    )

    verified_at = parse_outcome_timestamp(
        read_field(
            row,
            config,
            "verified_at",
        )
    )

    available_at = parse_outcome_timestamp(
        read_field(
            row,
            config,
            "available_at",
        )
    )

    if start_at >= end_at:
        raise ValueError("Outcome interval must have a positive duration")

    if not end_at <= verified_at <= available_at <= as_of:
        raise ValueError("Outcome evidence timing is invalid or unavailable at cutoff")

    if outcome_type == EVENT:
        if not incident_id:
            raise ValueError("Landslide event requires an incident identifier")

    elif outcome_type == NO_EVENT:
        if incident_id:
            raise ValueError("Non-event coverage cannot contain an incident identifier")

        if coverage_scope != "ZONE_WIDE":
            raise ValueError("Non-event evidence requires explicit zone-wide coverage")

    record = {
        "catalog_id": config.catalog_id,
        "source_name": config.source_name,
        "record_id": record_id,
        "incident_id": incident_id or None,
        "external_zone_id": external_zone_id,
        "zone_id": zone_mapping.zone_id,
        "zone_mapping_reference": (zone_mapping.mapping_reference),
        "target_source_origin": (config.target_source_origin.value),
        "outcome_type": outcome_type,
        "start_at": start_at.isoformat(),
        "end_at": end_at.isoformat(),
        "verified_at": verified_at.isoformat(),
        "available_at": available_at.isoformat(),
        "declared_verification_status": (verification_status),
        "source_reference": source_reference,
        "verification_reference": verification_reference,
        "coverage_scope": (coverage_scope or None),
        "declared_verification_accepted": True,
        "independent_source_verification_performed": False,
        "physical_zone_mapping_independently_verified": False,
        "training_label_generated": False,
        "production_approval": False,
    }

    record["outcome_record_sha256"] = canonical_sha256(record)

    return record


def parse_outcome_csv(
    payload: bytes,
    *,
    config: LandslideOutcomeConfig,
    as_of: datetime,
) -> tuple[list, list, int, int]:
    """Read CSV records and reject conflicting record identities."""

    text = payload.decode(config.encoding)

    reader = csv.DictReader(
        io.StringIO(
            text,
            newline="",
        ),
        delimiter=config.delimiter,
        strict=True,
    )

    headers = reader.fieldnames

    if not headers:
        raise ValueError("Outcome CSV header is missing")

    if len(set(headers)) != len(headers):
        raise ValueError("Duplicate outcome CSV headers")

    missing_columns = set(config.column_mapping.values()) - set(headers)

    if missing_columns:
        raise ValueError("Missing outcome CSV columns: " + ", ".join(sorted(missing_columns)))

    accepted = {}

    conflicting_ids = set()

    issues = []

    duplicate_count = 0

    input_row_count = 0

    for row in reader:
        input_row_count += 1

        line_number = reader.line_num

        if None in row or any(value is None for value in row.values()):
            issues.append(
                {
                    "line": line_number,
                    "reason": "Malformed CSV row",
                }
            )

            continue

        try:
            normalized = normalize_outcome_record(
                row,
                config=config,
                as_of=as_of,
            )

        except ValueError as exc:
            issues.append(
                {
                    "line": line_number,
                    "reason": str(exc),
                }
            )

            continue

        record_id = normalized["record_id"]

        if record_id in conflicting_ids:
            issues.append(
                {
                    "line": line_number,
                    "record_id": record_id,
                    "reason": ("Previously conflicting record identity"),
                }
            )

            continue

        previous = accepted.get(record_id)

        if previous is None:
            accepted[record_id] = normalized

            continue

        if previous == normalized:
            duplicate_count += 1

            continue

        conflicting_ids.add(record_id)

        del accepted[record_id]

        issues.append(
            {
                "line": line_number,
                "record_id": record_id,
                "reason": ("Conflicting outcome record identity; all versions excluded"),
            }
        )

    records = sorted(
        accepted.values(),
        key=lambda record: (
            record["zone_id"],
            record["start_at"],
            record["record_id"],
        ),
    )

    return (
        records,
        issues,
        duplicate_count,
        input_row_count,
    )


def build_landslide_outcome_report(
    *,
    config: LandslideOutcomeConfig,
    csv_path: str | Path | None = None,
    as_of: datetime,
) -> dict:
    """Build a checksummed catalog of documented outcomes."""

    as_of = normalize_as_of(as_of)

    records = []

    issues = []

    duplicate_count = 0

    input_row_count = 0

    file_sha256 = None

    file_name = None

    if csv_path is None:
        status = "NO_OUTCOME_DATASET_CONFIGURED"

    else:
        if not config.configured:
            raise ValueError(
                "Configure source name, target source origin "
                "and zone mappings before importing an outcome CSV"
            )

        path = Path(csv_path)

        payload = path.read_bytes()

        file_name = path.name

        file_sha256 = hashlib.sha256(payload).hexdigest()

        (
            records,
            issues,
            duplicate_count,
            input_row_count,
        ) = parse_outcome_csv(
            payload,
            config=config,
            as_of=as_of,
        )

        if not records:
            status = "NO_ACCEPTED_OUTCOME_RECORDS"

        elif issues:
            status = "OUTCOME_RECORDS_REQUIRE_REVIEW"

        else:
            status = "OUTCOME_RECORDS_IMPORTED"

    events = [record for record in records if record["outcome_type"] == EVENT]

    non_event_coverage = [record for record in records if record["outcome_type"] == NO_EVENT]

    accepted_count = len(records)

    excluded_count = input_row_count - accepted_count - duplicate_count

    distinct_incident_ids = {record["incident_id"] for record in events}

    report = {
        "adapter_version": ADAPTER_VERSION,
        "status": status,
        "catalog_id": config.catalog_id,
        "source_name": config.source_name,
        "target_source_origin": (
            config.target_source_origin.value if config.target_source_origin is not None else None
        ),
        "imported_as_of": as_of.isoformat(),
        "configuration_complete": (config.configured),
        "configuration_sha256": (canonical_sha256(config.model_dump(mode="json"))),
        "source_file_name": file_name,
        "source_file_sha256": file_sha256,
        "input_row_count": input_row_count,
        "accepted_record_count": accepted_count,
        "excluded_record_count": excluded_count,
        "duplicate_record_count": duplicate_count,
        "issue_count": len(issues),
        "landslide_event_record_count": len(events),
        "distinct_catalog_incident_id_count": len(distinct_incident_ids),
        "non_event_coverage_record_count": len(non_event_coverage),
        "mapped_zone_count": len({record["zone_id"] for record in records}),
        "both_outcome_types_present": bool(events and non_event_coverage),
        "records": records,
        "issues": issues,
        "interval_semantics": ("HALF_OPEN_START_INCLUSIVE_END_EXCLUSIVE"),
        "unknown_periods_assumed_negative": False,
        "independent_source_verification_performed": False,
        "incident_deduplication_across_catalogs_completed": False,
        "zone_mapping_independently_verified": False,
        "overlapping_outcome_windows_resolved": False,
        "training_labels_generated": False,
        "landslide_model_trained": False,
        "risk_classification_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["outcome_report_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description=("Import documented historical landslide outcomes")
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--csv",
        type=Path,
        default=None,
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

    config = load_landslide_outcome_config(args.config)

    as_of = datetime.now(UTC) if args.as_of is None else parse_outcome_timestamp(args.as_of)

    report = build_landslide_outcome_report(
        config=config,
        csv_path=args.csv,
        as_of=as_of,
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
            ensure_ascii=False,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in {
            "records",
            "issues",
        }
    }

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Landslide outcome report: {args.output}")


if __name__ == "__main__":
    main()
