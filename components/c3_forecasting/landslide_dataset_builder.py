"""Build candidate C3 landslide ML datasets from aligned historical features."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from components.c3_forecasting.landslide_outcome_adapter import (
    parse_outcome_timestamp,
)
from components.c3_forecasting.landslide_target_alignment import (
    build_landslide_alignment_report,
)
from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

DATASET_VERSION = "landslide-dataset-builder-1.0.0"

CONFIGURATION_FIELDS = (
    "registry_sha256",
    "readiness_policy_sha256",
    "feature_config_sha256",
    "cross_sensor_config_sha256",
)

FORBIDDEN_FEATURE_NAMES = {
    "target",
    "label",
    "candidate_label",
    "actual_value",
    "actual_outcome",
    "landslide_event",
    "landslide_probability",
    "incident_id",
    "outcome_type",
    "verification_status",
}


def validate_feature_selection(
    feature_names,
) -> tuple[str, ...] | None:
    """Validate optional explicit feature selection."""

    if feature_names is None:
        return None

    names = tuple(feature_names)

    if not names:
        raise ValueError("Feature selection cannot be empty")

    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError("Invalid selected feature name")

    if len(set(names)) != len(names):
        raise ValueError("Duplicate selected feature names")

    return tuple(sorted(names))


def validate_feature_value(
    value,
) -> float | int | None:
    """Preserve missing and zero values without accepting invalid numerics."""

    if value is None:
        return None

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Feature value must be finite numeric data or null")

    return value


def extract_zone_features(
    zone_row: dict,
    *,
    selected_features: tuple[str, ...] | None,
) -> tuple[dict, str | None]:
    """Extract only environmental feature values from a zone row."""

    raw_features = zone_row.get("features")

    if not isinstance(raw_features, dict):
        return {}, "ZONE_FEATURE_VALUES_UNAVAILABLE"

    if selected_features is None:
        names = sorted(raw_features)

    else:
        names = selected_features

    if not names:
        return {}, "NO_ENVIRONMENTAL_FEATURES"

    values = {}

    for name in names:
        if name.lower() in FORBIDDEN_FEATURE_NAMES:
            return {}, "OUTCOME_DERIVED_FEATURE_REJECTED"

        if name not in raw_features:
            return {}, "SELECTED_FEATURE_MISSING"

        try:
            values[name] = validate_feature_value(raw_features[name])

        except ValueError:
            return {}, "INVALID_FEATURE_VALUE"

    if not any(value is not None for value in values.values()):
        return {}, "ALL_FEATURE_VALUES_MISSING"

    return values, None


def verify_alignment_inputs(
    *,
    alignment_report: dict,
    outcome_report: dict,
    snapshots: list[dict],
) -> None:
    """Rebuild alignment from original inputs to prevent inconsistent labels."""

    verify_document(
        alignment_report,
        "alignment_report_sha256",
    )

    verify_document(
        outcome_report,
        "outcome_report_sha256",
    )

    if alignment_report["parent_outcome_report_sha256"] != outcome_report["outcome_report_sha256"]:
        raise ValueError("Alignment outcome parent mismatch")

    rebuilt = build_landslide_alignment_report(
        snapshots=snapshots,
        outcome_report=outcome_report,
        source_origin=alignment_report["source_origin"],
        horizons_seconds=alignment_report["requested_horizons_seconds"],
        as_of=parse_outcome_timestamp(alignment_report["aligned_as_of"]),
        maximum_windows=alignment_report["maximum_windows"],
    )

    if rebuilt["alignment_report_sha256"] != alignment_report["alignment_report_sha256"]:
        raise ValueError("Rebuilt historical alignment does not match")


def build_snapshot_index(
    snapshots: list[dict],
) -> dict:
    """Index the original checksummed feature snapshots."""

    index = {}

    for snapshot in snapshots:
        verify_document(
            snapshot,
            "snapshot_sha256",
        )

        checksum = snapshot["snapshot_sha256"]

        index[checksum] = snapshot

    return index


def find_zone_feature_row(
    snapshot: dict,
    alignment_row: dict,
) -> dict:
    """Find the exact zone feature row referenced by target alignment."""

    matching = [
        row for row in snapshot["zone_feature_rows"] if row["zone_id"] == alignment_row["zone_id"]
    ]

    if len(matching) != 1:
        raise ValueError("Expected exactly one matching zone feature row")

    row = matching[0]

    if canonical_sha256(row) != alignment_row["zone_feature_row_sha256"]:
        raise ValueError("Zone feature row checksum mismatch")

    if row["feature_schema_sha256"] != alignment_row["feature_schema_sha256"]:
        raise ValueError("Zone feature schema mismatch")

    return row


def build_candidate_example(
    *,
    alignment_row: dict,
    snapshot: dict,
    selected_features: tuple[str, ...] | None,
    aligned_as_of,
) -> tuple[dict | None, str | None]:
    """Combine one historical environmental feature row and outcome label."""

    verify_document(
        alignment_row,
        "alignment_row_sha256",
    )

    candidate_label = alignment_row["candidate_label"]

    if candidate_label is None:
        return None, "UNKNOWN_OR_PENDING_OUTCOME"

    if isinstance(candidate_label, bool) or candidate_label not in (0, 1):
        raise ValueError("Invalid candidate outcome label")

    if snapshot["snapshot_sha256"] != alignment_row["snapshot_sha256"]:
        raise ValueError("Feature snapshot identity mismatch")

    if snapshot["source_origin"] != alignment_row["source_origin"]:
        raise ValueError("Feature and outcome source mismatch")

    origin = parse_outcome_timestamp(alignment_row["forecast_origin"])

    snapshot_origin = parse_outcome_timestamp(snapshot["forecast_origin"])

    if origin != snapshot_origin:
        raise ValueError("Historical feature origin mismatch")

    target_at = parse_outcome_timestamp(alignment_row["target_at"])

    label_available_at = parse_outcome_timestamp(alignment_row["label_available_at"])

    if not origin < target_at <= aligned_as_of:
        raise ValueError("Target window not matured at alignment cutoff")

    if not origin < label_available_at <= aligned_as_of:
        raise ValueError("Invalid label availability timestamp")

    history_start_value = snapshot.get("history_start")

    if history_start_value is None:
        return None, "FEATURE_HISTORY_BOUNDARY_MISSING"

    history_start = parse_outcome_timestamp(history_start_value)

    if history_start >= origin:
        raise ValueError("Invalid historical feature window")

    configuration = {}

    for field in CONFIGURATION_FIELDS:
        value = snapshot.get(field)

        if not isinstance(value, str) or not value:
            return None, "FEATURE_CONFIGURATION_IDENTITY_MISSING"

        configuration[field] = value

    if configuration["registry_sha256"] != alignment_row["registry_sha256"]:
        raise ValueError("Feature registry mismatch")

    zone_row = find_zone_feature_row(
        snapshot,
        alignment_row,
    )

    feature_values, issue = extract_zone_features(
        zone_row,
        selected_features=selected_features,
    )

    if issue is not None:
        return None, issue

    group_contract = {
        "source_origin": alignment_row["source_origin"],
        "zone_id": alignment_row["zone_id"],
        "horizon_seconds": alignment_row["horizon_seconds"],
        "feature_schema_sha256": alignment_row["feature_schema_sha256"],
        "feature_configuration": configuration,
        "feature_names": list(feature_values),
    }

    group_id = canonical_sha256(group_contract)

    example = {
        "group_id": group_id,
        "group_contract": group_contract,
        "target_window_id": alignment_row["target_window_id"],
        "alignment_row_sha256": alignment_row["alignment_row_sha256"],
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "zone_feature_row_sha256": alignment_row["zone_feature_row_sha256"],
        "source_origin": alignment_row["source_origin"],
        "zone_id": alignment_row["zone_id"],
        "history_start": history_start.isoformat(),
        "forecast_origin": origin.isoformat(),
        "target_at": target_at.isoformat(),
        "horizon_seconds": alignment_row["horizon_seconds"],
        "label_available_at": (label_available_at.isoformat()),
        "features": feature_values,
        "feature_count": len(feature_values),
        "available_feature_count": sum(value is not None for value in feature_values.values()),
        "missing_feature_count": sum(value is None for value in feature_values.values()),
        "candidate_label": candidate_label,
        "label_status": alignment_row["label_status"],
        "outcome_record_ids": list(alignment_row["outcome_record_ids"]),
        "outcome_record_sha256_values": list(alignment_row["outcome_record_sha256_values"]),
        "incident_ids": list(alignment_row["incident_ids"]),
        "partition": "UNASSIGNED",
        "outcome_independently_verified": False,
        "feature_provenance_independently_verified": False,
        "training_authorized": False,
        "production_approval": False,
    }

    example["example_id"] = canonical_sha256(
        {
            "group_id": group_id,
            "target_window_id": example["target_window_id"],
            "alignment_row_sha256": example["alignment_row_sha256"],
            "snapshot_sha256": example["snapshot_sha256"],
        }
    )

    example["example_sha256"] = canonical_sha256(example)

    return example, None


def summarize_groups(
    examples: list[dict],
) -> list[dict]:
    """Separate zones, horizons and incompatible feature contracts."""

    grouped = defaultdict(list)

    for example in examples:
        grouped[example["group_id"]].append(example)

    groups = []

    for group_id, rows in sorted(grouped.items()):
        positives = [row for row in rows if row["candidate_label"] == 1]

        negatives = [row for row in rows if row["candidate_label"] == 0]

        incident_ids = {incident_id for row in positives for incident_id in row["incident_ids"]}

        groups.append(
            {
                "group_id": group_id,
                "group_contract": rows[0]["group_contract"],
                "example_count": len(rows),
                "candidate_positive_count": len(positives),
                "candidate_negative_count": len(negatives),
                "distinct_positive_incident_id_count": (len(incident_ids)),
                "distinct_forecast_origin_count": len({row["forecast_origin"] for row in rows}),
                "both_candidate_classes_present": bool(positives and negatives),
                "example_ids": [row["example_id"] for row in rows],
                "training_authorized": False,
            }
        )

    return groups


def build_landslide_training_dataset(
    *,
    alignment_report: dict,
    outcome_report: dict,
    snapshots: list[dict],
    feature_names=None,
) -> dict:
    """Construct a reproducible candidate landslide training dataset."""

    selected_features = validate_feature_selection(feature_names)

    verify_alignment_inputs(
        alignment_report=alignment_report,
        outcome_report=outcome_report,
        snapshots=snapshots,
    )

    snapshot_index = build_snapshot_index(snapshots)

    aligned_as_of = parse_outcome_timestamp(alignment_report["aligned_as_of"])

    examples = []

    exclusions = []

    seen_examples = set()

    exclusion_counts = Counter()

    for alignment_row in alignment_report["rows"]:
        snapshot_sha256 = alignment_row["snapshot_sha256"]

        if snapshot_sha256 not in snapshot_index:
            raise ValueError("Referenced historical snapshot missing")

        snapshot = snapshot_index[snapshot_sha256]

        example, issue = build_candidate_example(
            alignment_row=alignment_row,
            snapshot=snapshot,
            selected_features=selected_features,
            aligned_as_of=aligned_as_of,
        )

        if example is None:
            exclusion_counts[issue] += 1

            exclusions.append(
                {
                    "target_window_id": (alignment_row["target_window_id"]),
                    "zone_id": alignment_row["zone_id"],
                    "forecast_origin": (alignment_row["forecast_origin"]),
                    "horizon_seconds": (alignment_row["horizon_seconds"]),
                    "reason": issue,
                }
            )

            continue

        if example["example_id"] in seen_examples:
            raise ValueError("Duplicate candidate example identity")

        seen_examples.add(example["example_id"])

        examples.append(example)

    examples.sort(
        key=lambda example: (
            example["forecast_origin"],
            example["zone_id"],
            example["horizon_seconds"],
            example["example_id"],
        )
    )

    groups = summarize_groups(examples)

    positive_count = sum(example["candidate_label"] == 1 for example in examples)

    negative_count = sum(example["candidate_label"] == 0 for example in examples)

    distinct_incident_ids = {
        incident_id
        for example in examples
        if example["candidate_label"] == 1
        for incident_id in example["incident_ids"]
    }

    if not alignment_report["rows"]:
        status = "NO_HISTORICAL_ALIGNMENT_ROWS"

    elif not examples:
        status = "NO_CANDIDATE_TRAINING_EXAMPLES"

    elif not any(group["both_candidate_classes_present"] for group in groups):
        status = "CANDIDATE_GROUPS_MISSING_ONE_CLASS"

    elif exclusions:
        status = "PARTIAL_CANDIDATE_DATASET_AVAILABLE"

    else:
        status = "CANDIDATE_DATASET_AVAILABLE"

    report = {
        "dataset_version": DATASET_VERSION,
        "status": status,
        "source_origin": alignment_report["source_origin"],
        "dataset_as_of": (aligned_as_of.isoformat()),
        "parent_alignment_report_sha256": (alignment_report["alignment_report_sha256"]),
        "parent_outcome_report_sha256": (outcome_report["outcome_report_sha256"]),
        "snapshot_sha256_values": sorted(snapshot_index),
        "requested_horizons_seconds": (alignment_report["requested_horizons_seconds"]),
        "feature_selection_policy": (
            "ALL_NUMERIC_ZONE_FEATURES"
            if selected_features is None
            else "EXPLICIT_ZONE_FEATURE_SELECTION"
        ),
        "selected_feature_names": (
            list(selected_features) if selected_features is not None else None
        ),
        "input_alignment_row_count": len(alignment_report["rows"]),
        "candidate_example_count": len(examples),
        "excluded_example_count": len(exclusions),
        "candidate_positive_count": positive_count,
        "candidate_negative_count": negative_count,
        "distinct_positive_incident_id_count": len(distinct_incident_ids),
        "candidate_group_count": len(groups),
        "groups_with_both_classes_count": sum(
            group["both_candidate_classes_present"] for group in groups
        ),
        "exclusion_counts": dict(sorted(exclusion_counts.items())),
        "groups": groups,
        "examples": examples,
        "exclusions": exclusions,
        "alignment_rebuilt_and_matched": True,
        "unknown_outcomes_assumed_negative": False,
        "missing_values_imputed": False,
        "dataset_scaling_performed": False,
        "class_balancing_performed": False,
        "independent_outcome_review_completed": False,
        "historical_feature_provenance_independently_verified": False,
        "chronological_split_completed": False,
        "model_training_authorized": False,
        "models_trained": False,
        "calibrated_landslide_probability_available": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["dataset_sha256"] = canonical_sha256(report)

    return report


def read_json(
    path: Path,
) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=("Build candidate landslide model training datasets")
    )

    parser.add_argument(
        "--alignment-report",
        type=Path,
        required=True,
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
        "--features",
        nargs="+",
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    report = build_landslide_training_dataset(
        alignment_report=read_json(args.alignment_report),
        outcome_report=read_json(args.outcome_report),
        snapshots=[read_json(path) for path in args.snapshots],
        feature_names=args.features,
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
            "groups",
            "examples",
            "exclusions",
        }
    }

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Landslide candidate training dataset: {args.output}")


if __name__ == "__main__":
    main()
