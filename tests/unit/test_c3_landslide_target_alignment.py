"""Unit tests for historical landslide outcome alignment."""

from datetime import UTC, datetime, timedelta

import pytest
from test_c3_landslide_outcome_adapter import (
    event_row,
    import_rows,
    make_config,
    non_event_row,
)

from components.c3_forecasting.landslide_outcome_adapter import (
    build_landslide_outcome_report,
)
from components.c3_forecasting.landslide_target_alignment import (
    build_landslide_alignment_report,
    validate_horizons,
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

EVENT_ORIGIN = datetime(
    2025,
    1,
    10,
    7,
    0,
    tzinfo=UTC,
)

NON_EVENT_ORIGIN = datetime(
    2025,
    1,
    2,
    0,
    0,
    tzinfo=UTC,
)

HORIZON = 10800


def seal(
    document,
    checksum_field,
):
    document.pop(
        checksum_field,
        None,
    )

    document[checksum_field] = canonical_sha256(document)

    return document


def make_snapshot(
    origin=EVENT_ORIGIN,
    *,
    zone_id="ZONE-01",
    source_origin="PHYSICAL_DEMO",
    include_zone=True,
):
    zone_rows = []

    if include_zone:
        zone_rows.append(
            {
                "zone_id": zone_id,
                "source_origin": source_origin,
                "forecast_origin": origin.isoformat(),
                "feature_schema_sha256": "b" * 64,
                "features": {
                    "soil_moisture_mean": 0.32,
                    "rainfall_latest": 10.0,
                },
            }
        )

    return seal(
        {
            "source_origin": source_origin,
            "forecast_origin": origin.isoformat(),
            "registry_sha256": "a" * 64,
            "zone_feature_rows": zone_rows,
        },
        "snapshot_sha256",
    )


def align(
    *,
    snapshots,
    outcome_report,
    horizons=None,
    as_of=AS_OF,
    maximum_windows=10000,
):
    return build_landslide_alignment_report(
        snapshots=snapshots,
        outcome_report=outcome_report,
        source_origin="PHYSICAL_DEMO",
        horizons_seconds=([HORIZON] if horizons is None else horizons),
        as_of=as_of,
        maximum_windows=maximum_windows,
    )


def test_positive_landslide_candidate(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot()],
        outcome_report=outcomes,
    )

    assert report["candidate_positive_count"] == 1

    assert report["rows"][0]["candidate_label"] == 1

    assert report["rows"][0]["incident_ids"] == ["INCIDENT-001"]


def test_negative_non_event_candidate(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [non_event_row()],
    )

    report = align(
        snapshots=[make_snapshot(NON_EVENT_ORIGIN)],
        outcome_report=outcomes,
    )

    assert report["candidate_negative_count"] == 1

    assert report["rows"][0]["candidate_label"] == 0


def test_unknown_outcome_not_negative(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot(NON_EVENT_ORIGIN)],
        outcome_report=outcomes,
    )

    row = report["rows"][0]

    assert row["candidate_label"] is None

    assert row["label_status"] == ("OUTCOME_UNKNOWN")


def test_partial_non_event_coverage(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [non_event_row()],
    )

    origin = datetime(
        2025,
        1,
        4,
        23,
        0,
        tzinfo=UTC,
    )

    report = align(
        snapshots=[make_snapshot(origin)],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["candidate_label"] is None

    assert report["rows"][0]["label_status"] == ("INCOMPLETE_NON_EVENT_COVERAGE")


def test_event_boundary_uncertainty(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    origin = datetime(
        2025,
        1,
        10,
        8,
        30,
        tzinfo=UTC,
    )

    report = align(
        snapshots=[make_snapshot(origin)],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["label_status"] == ("EVENT_TIME_BOUNDARY_UNCERTAIN")

    assert report["rows"][0]["candidate_label"] is None


def test_conflicting_event_and_non_event(
    tmp_path,
):
    coverage = non_event_row(
        start_at="2025-01-10T07:00:00+00:00",
        end_at="2025-01-10T12:00:00+00:00",
        verified_at="2025-01-11T10:00:00+00:00",
        available_at="2025-01-12T10:00:00+00:00",
    )

    outcomes = import_rows(
        tmp_path,
        [
            event_row(),
            coverage,
        ],
    )

    report = align(
        snapshots=[make_snapshot()],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["label_status"] == ("CONFLICTING_EVENT_AND_NON_EVENT_EVIDENCE")

    assert report["rows"][0]["candidate_label"] is None


def test_adjacent_non_event_coverage(
    tmp_path,
):
    first = non_event_row(
        record_id="COVERAGE-01",
        start_at="2025-01-02T00:00:00+00:00",
        end_at="2025-01-02T01:00:00+00:00",
    )

    second = non_event_row(
        record_id="COVERAGE-02",
        start_at="2025-01-02T01:00:00+00:00",
        end_at="2025-01-02T03:00:00+00:00",
    )

    outcomes = import_rows(
        tmp_path,
        [
            first,
            second,
        ],
    )

    report = align(
        snapshots=[make_snapshot(NON_EVENT_ORIGIN)],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["candidate_label"] == 0

    assert len(report["rows"][0]["outcome_record_ids"]) == 2


def test_non_event_coverage_gap(
    tmp_path,
):
    first = non_event_row(
        record_id="COVERAGE-01",
        start_at="2025-01-02T00:00:00+00:00",
        end_at="2025-01-02T01:00:00+00:00",
    )

    second = non_event_row(
        record_id="COVERAGE-02",
        start_at="2025-01-02T02:00:00+00:00",
        end_at="2025-01-02T03:00:00+00:00",
    )

    outcomes = import_rows(
        tmp_path,
        [
            first,
            second,
        ],
    )

    report = align(
        snapshots=[make_snapshot(NON_EVENT_ORIGIN)],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["candidate_label"] is None


def test_pending_target_window(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot(AS_OF)],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["label_status"] == ("TARGET_WINDOW_PENDING")


def test_empty_zone_snapshot(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot(include_zone=False)],
        outcome_report=outcomes,
    )

    assert report["status"] == ("NO_HISTORICAL_TARGET_WINDOWS")

    assert report["target_window_count"] == 0


def test_missing_outcome_catalog():
    outcomes = build_landslide_outcome_report(
        config=make_config(),
        csv_path=None,
        as_of=AS_OF,
    )

    report = align(
        snapshots=[make_snapshot()],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["candidate_label"] is None

    assert report["candidate_labels_generated"] is False


def test_catalog_issues_block_alignment(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [
            event_row(),
            non_event_row(verification_status="UNVERIFIED"),
        ],
    )

    report = align(
        snapshots=[make_snapshot()],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["candidate_label"] is None

    assert report["outcome_catalog_accepted_for_candidate_alignment"] is False


def test_dynamic_horizons(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot()],
        outcome_report=outcomes,
        horizons=[
            1800,
            3600,
            10800,
            86400,
        ],
    )

    assert report["requested_horizons_seconds"] == [
        1800,
        3600,
        10800,
        86400,
    ]

    assert report["target_window_count"] == 4


def test_invalid_horizons():
    with pytest.raises(ValueError):
        validate_horizons([0])

    with pytest.raises(ValueError):
        validate_horizons([True])


def test_duplicate_horizons_rejected():
    with pytest.raises(
        ValueError,
        match="Duplicate",
    ):
        validate_horizons(
            [
                3600,
                3600,
            ]
        )


def test_duplicate_snapshot_not_counted(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    snapshot = make_snapshot()

    report = align(
        snapshots=[
            snapshot,
            snapshot,
        ],
        outcome_report=outcomes,
    )

    assert report["unique_snapshot_count"] == 1

    assert report["target_window_count"] == 1


def test_conflicting_snapshot_windows(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    first = make_snapshot()

    second = make_snapshot()

    second["registry_sha256"] = "c" * 64

    seal(
        second,
        "snapshot_sha256",
    )

    with pytest.raises(
        ValueError,
        match="Conflicting",
    ):
        align(
            snapshots=[
                first,
                second,
            ],
            outcome_report=outcomes,
        )


def test_source_mismatch_rejected(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    with pytest.raises(
        ValueError,
        match="source",
    ):
        align(
            snapshots=[make_snapshot(source_origin="SIMULATED")],
            outcome_report=outcomes,
        )


def test_zone_separation(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot(zone_id="ZONE-02")],
        outcome_report=outcomes,
    )

    assert report["rows"][0]["candidate_label"] is None


def test_future_catalog_cutoff_rejected(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    with pytest.raises(
        ValueError,
        match="postdates",
    ):
        align(
            snapshots=[make_snapshot()],
            outcome_report=outcomes,
            as_of=AS_OF - timedelta(days=1),
        )


def test_window_limit(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    with pytest.raises(
        ValueError,
        match="Maximum",
    ):
        align(
            snapshots=[make_snapshot()],
            outcome_report=outcomes,
            horizons=[
                3600,
                10800,
            ],
            maximum_windows=1,
        )


def test_catalog_integrity_rejected(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    outcomes["accepted_record_count"] = 100

    with pytest.raises(ValueError):
        align(
            snapshots=[make_snapshot()],
            outcome_report=outcomes,
        )


def test_alignment_report_checksum(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [event_row()],
    )

    report = align(
        snapshots=[make_snapshot()],
        outcome_report=outcomes,
    )

    checksum = report.pop("alignment_report_sha256")

    assert checksum == canonical_sha256(report)


def test_no_model_training_authorization(
    tmp_path,
):
    outcomes = import_rows(
        tmp_path,
        [
            event_row(),
            non_event_row(),
        ],
    )

    report = align(
        snapshots=[
            make_snapshot(),
            make_snapshot(NON_EVENT_ORIGIN),
        ],
        outcome_report=outcomes,
    )

    assert report["both_candidate_classes_present"] is True

    assert report["model_training_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
