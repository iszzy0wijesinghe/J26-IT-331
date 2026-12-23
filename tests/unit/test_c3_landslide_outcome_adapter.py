"""Unit tests for documented landslide outcome imports."""

import csv
from datetime import UTC, datetime

import pytest

from components.c3_forecasting.landslide_outcome_adapter import (
    REQUIRED_FIELDS,
    LandslideOutcomeConfig,
    build_landslide_outcome_report,
    load_landslide_outcome_config,
    parse_outcome_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

AS_OF = datetime(
    2026,
    12,
    21,
    12,
    0,
    tzinfo=UTC,
)


def make_config(
    **overrides,
):
    data = {
        "config_version": "test-1.0.0",
        "catalog_id": "test-catalog",
        "source_name": "CONTROLLED_TEST_DATA",
        "target_source_origin": "PHYSICAL_DEMO",
        "encoding": "utf-8-sig",
        "delimiter": ",",
        "column_mapping": {field: field for field in REQUIRED_FIELDS},
        "outcome_mapping": {
            "LANDSLIDE_EVENT": "LANDSLIDE_EVENT",
            "NO_EVENT_COVERAGE": "NO_EVENT_COVERAGE",
        },
        "verified_status_values": ["VERIFIED"],
        "zone_mapping": {
            "EXTERNAL-01": {
                "zone_id": "ZONE-01",
                "mapping_reference": ("TEST-MAPPING-REFERENCE"),
            },
        },
    }

    data.update(overrides)

    return LandslideOutcomeConfig.model_validate(data)


def event_row(
    **overrides,
):
    row = {
        "record_id": "RECORD-001",
        "incident_id": "INCIDENT-001",
        "external_zone_id": "EXTERNAL-01",
        "outcome_type": "LANDSLIDE_EVENT",
        "start_at": "2025-01-10T08:00:00+00:00",
        "end_at": "2025-01-10T09:00:00+00:00",
        "verified_at": "2025-01-11T10:00:00+00:00",
        "available_at": "2025-01-12T10:00:00+00:00",
        "verification_status": "VERIFIED",
        "source_reference": "TEST-SOURCE-001",
        "verification_reference": "TEST-VERIFICATION-001",
        "coverage_scope": "",
    }

    row.update(overrides)

    return row


def non_event_row(
    **overrides,
):
    row = {
        "record_id": "RECORD-002",
        "incident_id": "",
        "external_zone_id": "EXTERNAL-01",
        "outcome_type": "NO_EVENT_COVERAGE",
        "start_at": "2025-01-01T00:00:00+00:00",
        "end_at": "2025-01-05T00:00:00+00:00",
        "verified_at": "2025-01-06T10:00:00+00:00",
        "available_at": "2025-01-07T10:00:00+00:00",
        "verification_status": "VERIFIED",
        "source_reference": "TEST-COVERAGE-001",
        "verification_reference": "TEST-COVERAGE-VERIFICATION-001",
        "coverage_scope": "ZONE_WIDE",
    }

    row.update(overrides)

    return row


def write_csv(
    tmp_path,
    rows,
    *,
    columns=None,
):
    path = tmp_path / "outcomes.csv"

    with path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(list(REQUIRED_FIELDS) if columns is None else columns),
        )

        writer.writeheader()

        writer.writerows(rows)

    return path


def import_rows(
    tmp_path,
    rows,
    *,
    config=None,
):
    path = write_csv(
        tmp_path,
        rows,
    )

    return build_landslide_outcome_report(
        config=(make_config() if config is None else config),
        csv_path=path,
        as_of=AS_OF,
    )


def test_default_configuration():
    config = load_landslide_outcome_config()

    assert config.config_version == ("1.0.0")

    assert set(config.column_mapping) == set(REQUIRED_FIELDS)


def test_no_dataset_configured():
    report = build_landslide_outcome_report(
        config=make_config(
            source_name=None,
            target_source_origin=None,
            zone_mapping={},
        ),
        as_of=AS_OF,
    )

    assert report["status"] == ("NO_OUTCOME_DATASET_CONFIGURED")

    assert report["records"] == []

    assert report["accepted_record_count"] == 0


def test_landslide_event_import(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row()],
    )

    assert report["status"] == ("OUTCOME_RECORDS_IMPORTED")

    assert report["landslide_event_record_count"] == 1

    assert report["records"][0]["incident_id"] == "INCIDENT-001"


def test_non_event_coverage_import(tmp_path):
    report = import_rows(
        tmp_path,
        [non_event_row()],
    )

    assert report["non_event_coverage_record_count"] == 1

    assert report["records"][0]["coverage_scope"] == "ZONE_WIDE"


def test_both_outcome_types_imported(tmp_path):
    report = import_rows(
        tmp_path,
        [
            event_row(),
            non_event_row(),
        ],
    )

    assert report["both_outcome_types_present"] is True

    assert report["accepted_record_count"] == 2


def test_unmapped_zone_excluded(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(external_zone_id="UNKNOWN")],
    )

    assert report["accepted_record_count"] == 0

    assert report["excluded_record_count"] == 1


def test_unverified_outcome_excluded(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(verification_status="UNVERIFIED")],
    )

    assert report["landslide_event_record_count"] == 0


def test_missing_source_reference(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(source_reference="")],
    )

    assert report["accepted_record_count"] == 0


def test_missing_verification_reference(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(verification_reference="")],
    )

    assert report["accepted_record_count"] == 0


def test_event_requires_incident_id(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(incident_id="")],
    )

    assert report["accepted_record_count"] == 0


def test_non_event_requires_zone_wide_coverage(
    tmp_path,
):
    report = import_rows(
        tmp_path,
        [non_event_row(coverage_scope="PARTIAL")],
    )

    assert report["non_event_coverage_record_count"] == 0


def test_invalid_event_duration(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(end_at="2025-01-10T07:00:00+00:00")],
    )

    assert report["accepted_record_count"] == 0


def test_explicit_timezone_required():
    with pytest.raises(
        ValueError,
        match="timezone",
    ):
        parse_outcome_timestamp("2025-01-01T10:00:00")


def test_timezone_normalization():
    result = parse_outcome_timestamp("2025-01-01T10:00:00+05:30")

    assert result.isoformat() == ("2025-01-01T04:30:00+00:00")


def test_future_availability_excluded(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row(available_at="2027-01-01T00:00:00+00:00")],
    )

    assert report["accepted_record_count"] == 0


def test_duplicate_record_not_counted(tmp_path):
    report = import_rows(
        tmp_path,
        [
            event_row(),
            event_row(),
        ],
    )

    assert report["accepted_record_count"] == 1

    assert report["duplicate_record_count"] == 1


def test_conflicting_record_identity(tmp_path):
    report = import_rows(
        tmp_path,
        [
            event_row(),
            event_row(incident_id="DIFFERENT-INCIDENT"),
        ],
    )

    assert report["accepted_record_count"] == 0

    assert report["excluded_record_count"] == 2


def test_configurable_column_mapping(tmp_path):
    mapping = {field: (f"external_{field}") for field in REQUIRED_FIELDS}

    config = make_config(column_mapping=mapping)

    original = event_row()

    mapped_row = {mapping[field]: value for field, value in original.items()}

    path = write_csv(
        tmp_path,
        [mapped_row],
        columns=list(mapping.values()),
    )

    report = build_landslide_outcome_report(
        config=config,
        csv_path=path,
        as_of=AS_OF,
    )

    assert report["accepted_record_count"] == 1


def test_report_checksum(tmp_path):
    report = import_rows(
        tmp_path,
        [event_row()],
    )

    checksum = report.pop("outcome_report_sha256")

    assert checksum == canonical_sha256(report)


def test_unknown_periods_not_assumed_negative(
    tmp_path,
):
    report = import_rows(
        tmp_path,
        [event_row()],
    )

    assert report["non_event_coverage_record_count"] == 0

    assert report["unknown_periods_assumed_negative"] is False


def test_no_independent_verification_claim(
    tmp_path,
):
    report = import_rows(
        tmp_path,
        [event_row()],
    )

    assert report["independent_source_verification_performed"] is False

    assert report["zone_mapping_independently_verified"] is False


def test_no_training_or_warning_authorization(
    tmp_path,
):
    report = import_rows(
        tmp_path,
        [
            event_row(),
            non_event_row(),
        ],
    )

    assert report["training_labels_generated"] is False

    assert report["landslide_model_trained"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
