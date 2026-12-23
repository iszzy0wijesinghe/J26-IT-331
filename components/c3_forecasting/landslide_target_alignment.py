"""Align historical C3 zone snapshots with documented landslide outcomes."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from components.c3_forecasting.landslide_outcome_adapter import (
    EVENT,
    NO_EVENT,
    parse_outcome_timestamp,
)
from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from shared.enums import SourceOrigin

ALIGNMENT_VERSION = "landslide-target-alignment-1.0.0"

DEFAULT_MAXIMUM_WINDOWS = 10000


def normalize_timestamp(
    value: datetime,
) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required")

    return value.astimezone(UTC)


def validate_horizons(
    horizons_seconds,
) -> tuple[int, ...]:
    """Validate requested research target durations."""

    horizons = tuple(horizons_seconds)

    if not horizons:
        raise ValueError("At least one target horizon is required")

    for horizon in horizons:
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon <= 0:
            raise ValueError("Target horizons must be positive integers")

    if len(set(horizons)) != len(horizons):
        raise ValueError("Duplicate target horizons")

    return tuple(sorted(horizons))


def intervals_overlap(
    left_start: datetime,
    left_end: datetime,
    right_start: datetime,
    right_end: datetime,
) -> bool:
    """Use half-open intervals: start inclusive, end exclusive."""

    return left_start < right_end and right_start < left_end


def record_start(
    record: dict,
) -> datetime:
    return parse_outcome_timestamp(record["start_at"])


def record_end(
    record: dict,
) -> datetime:
    return parse_outcome_timestamp(record["end_at"])


def record_available(
    record: dict,
) -> datetime:
    return parse_outcome_timestamp(record["available_at"])


def verify_outcome_catalog(
    *,
    outcome_report: dict,
    source_origin: SourceOrigin,
    as_of: datetime,
) -> tuple[dict, bool]:
    """Check integrity, source identity and availability of outcomes."""

    verify_document(
        outcome_report,
        "outcome_report_sha256",
    )

    if outcome_report["interval_semantics"] != ("HALF_OPEN_START_INCLUSIVE_END_EXCLUSIVE"):
        raise ValueError("Unsupported outcome interval semantics")

    imported_at = parse_outcome_timestamp(outcome_report["imported_as_of"])

    if imported_at > as_of:
        raise ValueError("Outcome catalog postdates alignment cutoff")

    records = outcome_report["records"]

    if len(records) != outcome_report["accepted_record_count"]:
        raise ValueError("Outcome catalog record count mismatch")

    declared_source = outcome_report["target_source_origin"]

    if declared_source is not None:
        if SourceOrigin(declared_source) != source_origin:
            raise ValueError("Outcome source origin mismatch")

    elif records:
        raise ValueError("Outcome source identity is missing")

    grouped = defaultdict(list)

    seen_record_ids = set()

    for record in records:
        verify_document(
            record,
            "outcome_record_sha256",
        )

        if record["catalog_id"] != outcome_report["catalog_id"]:
            raise ValueError("Outcome catalog identity mismatch")

        if SourceOrigin(record["target_source_origin"]) != source_origin:
            raise ValueError("Outcome record source mismatch")

        record_id = record["record_id"]

        if record_id in seen_record_ids:
            raise ValueError("Duplicate outcome record identifier")

        seen_record_ids.add(record_id)

        start_at = record_start(record)

        end_at = record_end(record)

        verified_at = parse_outcome_timestamp(record["verified_at"])

        available_at = record_available(record)

        if not (start_at < end_at <= verified_at <= available_at <= imported_at <= as_of):
            raise ValueError("Invalid outcome evidence timing")

        if record.get("declared_verification_accepted") is not True:
            raise ValueError("Outcome verification declaration not accepted")

        if record["outcome_type"] == EVENT:
            if not record.get("incident_id"):
                raise ValueError("Missing incident identifier")

        elif record["outcome_type"] == NO_EVENT:
            if record.get("coverage_scope") != "ZONE_WIDE":
                raise ValueError("Non-event coverage is not zone-wide")

            if record.get("incident_id") is not None:
                raise ValueError("Non-event record contains an incident")

        else:
            raise ValueError("Unknown normalized outcome type")

        grouped[record["zone_id"]].append(record)

    eligible_catalog = (
        outcome_report["status"] == ("OUTCOME_RECORDS_IMPORTED")
        and outcome_report["issue_count"] == 0
        and outcome_report["excluded_record_count"] == 0
    )

    return grouped, eligible_catalog


def full_non_event_coverage(
    records: list[dict],
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[bool, list[dict]]:
    """Verify that declared non-event intervals cover a complete window."""

    cursor = window_start

    used_records = []

    ordered = sorted(
        records,
        key=lambda record: (
            record_start(record),
            record_end(record),
            record["record_id"],
        ),
    )

    for record in ordered:
        start_at = record_start(record)

        end_at = record_end(record)

        if end_at <= cursor:
            continue

        if start_at > cursor:
            return False, used_records

        used_records.append(record)

        cursor = max(
            cursor,
            end_at,
        )

        if cursor >= window_end:
            return True, used_records

    return False, used_records


def make_alignment_result(
    *,
    status: str,
    label: int | None,
    evidence: list[dict],
) -> dict:
    """Create a candidate outcome label with evidence provenance."""

    ordered = sorted(
        evidence,
        key=lambda record: record["record_id"],
    )

    return {
        "label_status": status,
        "candidate_label": label,
        "label_available_at": (
            max(record_available(record) for record in ordered).isoformat()
            if label is not None and ordered
            else None
        ),
        "outcome_record_ids": [record["record_id"] for record in ordered],
        "outcome_record_sha256_values": [record["outcome_record_sha256"] for record in ordered],
        "incident_ids": sorted(
            {record["incident_id"] for record in ordered if record.get("incident_id")}
        ),
        "evidence_independently_verified": False,
        "training_authorized": False,
        "production_approval": False,
    }


def align_outcome_window(
    *,
    zone_records: list[dict],
    window_start: datetime,
    window_end: datetime,
    as_of: datetime,
    eligible_catalog: bool,
) -> dict:
    """Align event and non-event evidence to one historical target window."""

    window_start = normalize_timestamp(window_start)

    window_end = normalize_timestamp(window_end)

    as_of = normalize_timestamp(as_of)

    if window_start >= window_end:
        raise ValueError("Invalid target window")

    if window_end > as_of:
        return make_alignment_result(
            status="TARGET_WINDOW_PENDING",
            label=None,
            evidence=[],
        )

    if not eligible_catalog:
        return make_alignment_result(
            status="OUTCOME_CATALOG_UNAVAILABLE_OR_REQUIRES_REVIEW",
            label=None,
            evidence=[],
        )

    overlapping = [
        record
        for record in zone_records
        if (
            record_available(record) <= as_of
            and intervals_overlap(
                record_start(record),
                record_end(record),
                window_start,
                window_end,
            )
        )
    ]

    events = [record for record in overlapping if record["outcome_type"] == EVENT]

    non_events = [record for record in overlapping if record["outcome_type"] == NO_EVENT]

    if events:
        conflicting = any(
            intervals_overlap(
                record_start(event),
                record_end(event),
                record_start(non_event),
                record_end(non_event),
            )
            for event in events
            for non_event in non_events
        )

        if conflicting:
            return make_alignment_result(
                status="CONFLICTING_EVENT_AND_NON_EVENT_EVIDENCE",
                label=None,
                evidence=overlapping,
            )

        incident_intervals = defaultdict(set)

        for event in zone_records:
            if event["outcome_type"] == EVENT and record_available(event) <= as_of:
                incident_intervals[event["incident_id"]].add(
                    (
                        record_start(event),
                        record_end(event),
                    )
                )

        if any(len(incident_intervals[event["incident_id"]]) > 1 for event in events):
            return make_alignment_result(
                status="CONFLICTING_INCIDENT_TIMING",
                label=None,
                evidence=events,
            )

        all_events_contained = all(
            window_start <= record_start(event) and record_end(event) <= window_end
            for event in events
        )

        if not all_events_contained:
            return make_alignment_result(
                status="EVENT_TIME_BOUNDARY_UNCERTAIN",
                label=None,
                evidence=events,
            )

        return make_alignment_result(
            status="CANDIDATE_LANDSLIDE_EVENT",
            label=1,
            evidence=events,
        )

    if non_events:
        covered, used_records = full_non_event_coverage(
            non_events,
            window_start=window_start,
            window_end=window_end,
        )

        if covered:
            return make_alignment_result(
                status="CANDIDATE_NO_EVENT",
                label=0,
                evidence=used_records,
            )

        return make_alignment_result(
            status="INCOMPLETE_NON_EVENT_COVERAGE",
            label=None,
            evidence=non_events,
        )

    return make_alignment_result(
        status="OUTCOME_UNKNOWN",
        label=None,
        evidence=[],
    )


def collect_snapshot_windows(
    *,
    snapshots: list[dict],
    source_origin: SourceOrigin,
    horizons_seconds: tuple[int, ...],
    as_of: datetime,
    maximum_windows: int,
) -> list[dict]:
    """Generate historical target windows from existing C3 zone snapshots."""

    windows = []

    seen_snapshots = set()

    seen_windows = set()

    for snapshot in snapshots:
        verify_document(
            snapshot,
            "snapshot_sha256",
        )

        if SourceOrigin(snapshot["source_origin"]) != source_origin:
            raise ValueError("Feature snapshot source mismatch")

        snapshot_id = snapshot["snapshot_sha256"]

        if snapshot_id in seen_snapshots:
            continue

        seen_snapshots.add(snapshot_id)

        origin = parse_outcome_timestamp(snapshot["forecast_origin"])

        if origin > as_of:
            raise ValueError("Feature snapshot origin postdates alignment cutoff")

        zone_rows = snapshot["zone_feature_rows"]

        seen_zones = set()

        for zone_row in zone_rows:
            zone_id = zone_row["zone_id"]

            if not isinstance(zone_id, str) or not zone_id.strip():
                raise ValueError("Invalid feature zone identifier")

            if zone_id in seen_zones:
                raise ValueError("Duplicate zone feature row")

            seen_zones.add(zone_id)

            if "source_origin" in zone_row:
                if SourceOrigin(zone_row["source_origin"]) != source_origin:
                    raise ValueError("Zone feature source mismatch")

            if "forecast_origin" in zone_row:
                row_origin = parse_outcome_timestamp(zone_row["forecast_origin"])

                if row_origin != origin:
                    raise ValueError("Zone feature origin mismatch")

            feature_schema_sha256 = zone_row["feature_schema_sha256"]

            for horizon in horizons_seconds:
                target_at = origin + timedelta(seconds=horizon)

                window_key = (
                    source_origin.value,
                    zone_id,
                    origin,
                    horizon,
                )

                if window_key in seen_windows:
                    raise ValueError("Conflicting historical snapshot windows")

                seen_windows.add(window_key)

                if len(windows) >= maximum_windows:
                    raise ValueError("Maximum planned target windows exceeded")

                window = {
                    "source_origin": source_origin.value,
                    "zone_id": zone_id,
                    "forecast_origin": origin.isoformat(),
                    "target_at": target_at.isoformat(),
                    "horizon_seconds": horizon,
                    "snapshot_sha256": snapshot_id,
                    "registry_sha256": snapshot["registry_sha256"],
                    "feature_schema_sha256": (feature_schema_sha256),
                    "zone_feature_row_sha256": (canonical_sha256(zone_row)),
                }

                window["target_window_id"] = canonical_sha256(window)

                windows.append(window)

    return sorted(
        windows,
        key=lambda window: (
            window["forecast_origin"],
            window["zone_id"],
            window["horizon_seconds"],
        ),
    )


def build_landslide_alignment_report(
    *,
    snapshots: list[dict],
    outcome_report: dict,
    source_origin: SourceOrigin | str,
    horizons_seconds,
    as_of: datetime,
    maximum_windows: int = DEFAULT_MAXIMUM_WINDOWS,
) -> dict:
    """Build candidate supervised labels for requested historical horizons."""

    origin = SourceOrigin(source_origin)

    as_of = normalize_timestamp(as_of)

    horizons = validate_horizons(horizons_seconds)

    if (
        isinstance(maximum_windows, bool)
        or not isinstance(maximum_windows, int)
        or maximum_windows <= 0
    ):
        raise ValueError("Maximum windows must be a positive integer")

    grouped_outcomes, eligible_catalog = verify_outcome_catalog(
        outcome_report=outcome_report,
        source_origin=origin,
        as_of=as_of,
    )

    windows = collect_snapshot_windows(
        snapshots=snapshots,
        source_origin=origin,
        horizons_seconds=horizons,
        as_of=as_of,
        maximum_windows=maximum_windows,
    )

    rows = []

    for window in windows:
        result = align_outcome_window(
            zone_records=grouped_outcomes.get(
                window["zone_id"],
                [],
            ),
            window_start=parse_outcome_timestamp(window["forecast_origin"]),
            window_end=parse_outcome_timestamp(window["target_at"]),
            as_of=as_of,
            eligible_catalog=eligible_catalog,
        )

        row = {
            **window,
            **result,
        }

        row["alignment_row_sha256"] = canonical_sha256(row)

        rows.append(row)

    positive_count = sum(row["candidate_label"] == 1 for row in rows)

    negative_count = sum(row["candidate_label"] == 0 for row in rows)

    unknown_count = sum(row["candidate_label"] is None for row in rows)

    distinct_incident_ids = {
        incident_id
        for row in rows
        if row["candidate_label"] == 1
        for incident_id in row["incident_ids"]
    }

    label_status_counts = Counter(row["label_status"] for row in rows)

    if not windows:
        status = "NO_HISTORICAL_TARGET_WINDOWS"

    elif not eligible_catalog:
        status = "OUTCOME_CATALOG_UNAVAILABLE_OR_REQUIRES_REVIEW"

    elif positive_count + negative_count == 0:
        status = "NO_CANDIDATE_LABELS"

    elif unknown_count:
        status = "PARTIAL_CANDIDATE_LABEL_ALIGNMENT"

    else:
        status = "CANDIDATE_LABEL_ALIGNMENT_COMPLETED"

    report = {
        "alignment_version": ALIGNMENT_VERSION,
        "status": status,
        "source_origin": origin.value,
        "aligned_as_of": as_of.isoformat(),
        "parent_outcome_report_sha256": (outcome_report["outcome_report_sha256"]),
        "input_snapshot_count": len(snapshots),
        "unique_snapshot_count": len({snapshot["snapshot_sha256"] for snapshot in snapshots}),
        "snapshot_sha256_values": sorted({snapshot["snapshot_sha256"] for snapshot in snapshots}),
        "requested_horizons_seconds": list(horizons),
        "maximum_windows": maximum_windows,
        "target_window_count": len(rows),
        "candidate_positive_count": (positive_count),
        "candidate_negative_count": (negative_count),
        "unknown_or_pending_count": (unknown_count),
        "distinct_positive_incident_id_count": len(distinct_incident_ids),
        "label_status_counts": dict(sorted(label_status_counts.items())),
        "rows": rows,
        "outcome_catalog_accepted_for_candidate_alignment": (eligible_catalog),
        "candidate_labels_generated": (positive_count + negative_count > 0),
        "both_candidate_classes_present": (positive_count > 0 and negative_count > 0),
        "unknown_periods_assumed_negative": False,
        "forecast_capability_established": False,
        "independent_outcome_verification_completed": False,
        "historical_feature_provenance_independently_verified": False,
        "chronological_training_split_completed": False,
        "model_training_authorized": False,
        "landslide_model_trained": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["alignment_report_sha256"] = canonical_sha256(report)

    return report


def read_json(
    path: Path,
) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=("Align historical C3 zone snapshots with documented landslide outcomes")
    )

    parser.add_argument(
        "--outcome-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--snapshots",
        type=Path,
        nargs="*",
        default=[],
    )

    parser.add_argument(
        "--source-origin",
        required=True,
        choices=[origin.value for origin in SourceOrigin],
    )

    parser.add_argument(
        "--horizons",
        type=int,
        nargs="+",
        required=True,
    )

    parser.add_argument(
        "--maximum-windows",
        type=int,
        default=DEFAULT_MAXIMUM_WINDOWS,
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

    report = build_landslide_alignment_report(
        snapshots=[read_json(path) for path in args.snapshots],
        outcome_report=read_json(args.outcome_report),
        source_origin=args.source_origin,
        horizons_seconds=args.horizons,
        as_of=(datetime.now(UTC) if args.as_of is None else parse_outcome_timestamp(args.as_of)),
        maximum_windows=args.maximum_windows,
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

    summary = {key: value for key, value in report.items() if key != "rows"}

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Landslide target alignment report: {args.output}")


if __name__ == "__main__":
    main()
