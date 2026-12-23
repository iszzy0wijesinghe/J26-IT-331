"""Chronological candidate dataset splitting for landslide classification."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StrictInt,
    model_validator,
)

from components.c3_forecasting.landslide_dataset_builder import (
    summarize_groups,
)
from components.c3_forecasting.landslide_outcome_adapter import (
    parse_outcome_timestamp,
)
from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

SPLIT_VERSION = "landslide-dataset-splitter-1.0.0"

DEFAULT_POLICY_PATH = Path(__file__).with_name("landslide_split_policy.json")

PARTITIONS = (
    "TRAINING",
    "VALIDATION",
    "TEST",
)


class LandslideSplitPolicy(BaseModel):
    """Configurable historical ML partition policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = Field(
        default="1.0.0",
        min_length=1,
    )

    training_fraction: FiniteFloat = Field(
        default=0.60,
        gt=0,
        lt=1,
    )

    validation_fraction: FiniteFloat = Field(
        default=0.20,
        gt=0,
        lt=1,
    )

    test_fraction: FiniteFloat = Field(
        default=0.20,
        gt=0,
        lt=1,
    )

    embargo_seconds: StrictInt = Field(
        default=86400,
        ge=0,
    )

    minimum_training_examples: StrictInt = Field(
        default=100,
        ge=2,
    )

    minimum_validation_examples: StrictInt = Field(
        default=20,
        ge=2,
    )

    minimum_test_examples: StrictInt = Field(
        default=20,
        ge=2,
    )

    minimum_training_positive_incidents: StrictInt = Field(
        default=3,
        ge=1,
    )

    minimum_validation_positive_incidents: StrictInt = Field(
        default=2,
        ge=1,
    )

    minimum_test_positive_incidents: StrictInt = Field(
        default=2,
        ge=1,
    )

    minimum_non_event_evidence_records_per_partition: StrictInt = Field(
        default=2,
        ge=1,
    )

    @model_validator(mode="after")
    def validate_policy(self):
        total = self.training_fraction + self.validation_fraction + self.test_fraction

        if not math.isclose(
            total,
            1.0,
            rel_tol=0.0,
            abs_tol=1e-9,
        ):
            raise ValueError("Partition fractions must sum to one")

        return self


def load_landslide_split_policy(
    path: str | Path | None = None,
) -> LandslideSplitPolicy:
    policy_path = DEFAULT_POLICY_PATH if path is None else Path(path)

    return LandslideSplitPolicy.model_validate_json(policy_path.read_text(encoding="utf-8-sig"))


def timestamp(
    example: dict,
    field: str,
):
    return parse_outcome_timestamp(example[field])


def validate_candidate_dataset(
    dataset: dict,
) -> list[dict]:
    """Validate dataset, example and group identities."""

    verify_document(
        dataset,
        "dataset_sha256",
    )

    if dataset["dataset_version"] != ("landslide-dataset-builder-1.0.0"):
        raise ValueError("Unsupported landslide dataset version")

    examples = dataset["examples"]

    if len(examples) != dataset["candidate_example_count"]:
        raise ValueError("Candidate example count mismatch")

    dataset_cutoff = parse_outcome_timestamp(dataset["dataset_as_of"])

    seen_example_ids = set()

    seen_window_ids = set()

    for example in examples:
        verify_document(
            example,
            "example_sha256",
        )

        example_id = example["example_id"]

        window_id = example["target_window_id"]

        if example_id in seen_example_ids:
            raise ValueError("Duplicate candidate example")

        if window_id in seen_window_ids:
            raise ValueError("Duplicate target window")

        seen_example_ids.add(example_id)

        seen_window_ids.add(window_id)

        if example["source_origin"] != dataset["source_origin"]:
            raise ValueError("Candidate dataset source mismatch")

        if example["partition"] != "UNASSIGNED":
            raise ValueError("Candidate dataset already assigned to a partition")

        contract = example["group_contract"]

        if canonical_sha256(contract) != example["group_id"]:
            raise ValueError("Candidate group identity mismatch")

        for field in (
            "source_origin",
            "zone_id",
            "horizon_seconds",
        ):
            if contract[field] != example[field]:
                raise ValueError(f"Candidate group contract mismatch: {field}")

        if set(contract["feature_names"]) != set(example["features"]):
            raise ValueError("Candidate feature names mismatch")

        history_start = timestamp(
            example,
            "history_start",
        )

        origin = timestamp(
            example,
            "forecast_origin",
        )

        target = timestamp(
            example,
            "target_at",
        )

        available_at = timestamp(
            example,
            "label_available_at",
        )

        horizon = example["horizon_seconds"]

        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon <= 0:
            raise ValueError("Invalid candidate target horizon")

        if target != origin + timedelta(seconds=horizon):
            raise ValueError("Candidate target horizon mismatch")

        if not (history_start < origin < target <= dataset_cutoff):
            raise ValueError("Invalid historical feature or target timing")

        if not origin < available_at <= dataset_cutoff:
            raise ValueError("Invalid candidate label availability")

        label = example["candidate_label"]

        if type(label) is not int or label not in (0, 1):
            raise ValueError("Invalid candidate label")

        incidents = example["incident_ids"]

        evidence_ids = example["outcome_record_ids"]

        if not evidence_ids:
            raise ValueError("Candidate outcome evidence is missing")

        if label == 1 and not incidents:
            raise ValueError("Positive example has no incident identifier")

        if label == 0 and incidents:
            raise ValueError("Negative example contains incident identifiers")

    if summarize_groups(examples) != dataset["groups"]:
        raise ValueError("Candidate dataset group summary mismatch")

    return examples


def chronological_partition(
    examples: list[dict],
    policy: LandslideSplitPolicy,
) -> tuple[dict, dict]:
    """Allocate entire forecast origins to chronological partitions."""

    origins = sorted(
        {
            timestamp(
                example,
                "forecast_origin",
            )
            for example in examples
        }
    )

    grouped = {partition: [] for partition in PARTITIONS}

    if len(origins) < 3:
        return grouped, {}

    count = len(origins)

    training_count = max(
        1,
        min(
            count - 2,
            math.floor(count * policy.training_fraction),
        ),
    )

    validation_count = max(
        1,
        min(
            count - training_count - 1,
            math.floor(count * policy.validation_fraction),
        ),
    )

    validation_start = origins[training_count]

    test_start = origins[training_count + validation_count]

    for example in examples:
        origin = timestamp(
            example,
            "forecast_origin",
        )

        if origin < validation_start:
            partition = "TRAINING"

        elif origin < test_start:
            partition = "VALIDATION"

        else:
            partition = "TEST"

        grouped[partition].append(example)

    validation_history_start = min(
        timestamp(
            example,
            "history_start",
        )
        for example in grouped["VALIDATION"]
    )

    test_history_start = min(
        timestamp(
            example,
            "history_start",
        )
        for example in grouped["TEST"]
    )

    embargo = timedelta(seconds=policy.embargo_seconds)

    training_cutoff = (
        min(
            validation_history_start,
            test_history_start,
        )
        - embargo
    )

    validation_cutoff = test_history_start - embargo

    boundaries = {
        "validation_origin_start": (validation_start.isoformat()),
        "test_origin_start": (test_start.isoformat()),
        "validation_earliest_history_start": (validation_history_start.isoformat()),
        "test_earliest_history_start": (test_history_start.isoformat()),
        "training_evidence_cutoff": (training_cutoff.isoformat()),
        "validation_evidence_cutoff": (validation_cutoff.isoformat()),
    }

    return grouped, boundaries


def make_exclusion(
    example: dict,
    partition: str | None,
    reasons: list[str],
) -> dict:
    """Record rather than silently discard an excluded example."""

    return {
        "example_id": example["example_id"],
        "group_id": example["group_id"],
        "proposed_partition": partition,
        "forecast_origin": example["forecast_origin"],
        "reasons": reasons,
    }


def purge_temporal_overlap(
    partitions: dict,
    boundaries: dict,
) -> tuple[dict, list]:
    """Remove examples whose outcome or availability crosses a later history."""

    retained = {partition: [] for partition in PARTITIONS}

    exclusions = []

    cutoffs = {
        "TRAINING": parse_outcome_timestamp(boundaries["training_evidence_cutoff"]),
        "VALIDATION": parse_outcome_timestamp(boundaries["validation_evidence_cutoff"]),
    }

    for partition in PARTITIONS:
        cutoff = cutoffs.get(partition)

        for example in partitions[partition]:
            reasons = []

            if cutoff is not None:
                if (
                    timestamp(
                        example,
                        "target_at",
                    )
                    > cutoff
                ):
                    reasons.append("TARGET_OVERLAPS_LATER_FEATURE_HISTORY_OR_EMBARGO")

                if (
                    timestamp(
                        example,
                        "label_available_at",
                    )
                    >= cutoff
                ):
                    reasons.append("LABEL_NOT_AVAILABLE_BEFORE_LATER_HISTORY_CUTOFF")

            if reasons:
                exclusions.append(
                    make_exclusion(
                        example,
                        partition,
                        reasons,
                    )
                )

            else:
                retained[partition].append(example)

    return retained, exclusions


def purge_shared_evidence(
    partitions: dict,
) -> tuple[dict, list]:
    """Remove incidents and outcome evidence shared across partitions."""

    incident_partitions = defaultdict(set)

    evidence_partitions = defaultdict(set)

    for partition in PARTITIONS:
        for example in partitions[partition]:
            for incident_id in example["incident_ids"]:
                incident_partitions[incident_id].add(partition)

            for evidence_id in example["outcome_record_ids"]:
                evidence_partitions[evidence_id].add(partition)

    shared_incidents = {
        incident_id for incident_id, assigned in (incident_partitions.items()) if len(assigned) > 1
    }

    shared_evidence = {
        evidence_id for evidence_id, assigned in (evidence_partitions.items()) if len(assigned) > 1
    }

    retained = {partition: [] for partition in PARTITIONS}

    exclusions = []

    for partition in PARTITIONS:
        for example in partitions[partition]:
            reasons = []

            if shared_incidents.intersection(example["incident_ids"]):
                reasons.append("INCIDENT_SHARED_ACROSS_PARTITIONS")

            if shared_evidence.intersection(example["outcome_record_ids"]):
                reasons.append("OUTCOME_EVIDENCE_SHARED_ACROSS_PARTITIONS")

            if reasons:
                exclusions.append(
                    make_exclusion(
                        example,
                        partition,
                        reasons,
                    )
                )

            else:
                retained[partition].append(example)

    return retained, exclusions


def summarize_partition(
    examples: list[dict],
) -> dict:
    """Summarize sample counts separately from distinct incidents."""

    positives = [example for example in examples if example["candidate_label"] == 1]

    negatives = [example for example in examples if example["candidate_label"] == 0]

    incident_ids = {incident_id for example in positives for incident_id in example["incident_ids"]}

    non_event_evidence_ids = {
        evidence_id for example in negatives for evidence_id in example["outcome_record_ids"]
    }

    return {
        "example_count": len(examples),
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "distinct_positive_incident_id_count": len(incident_ids),
        "distinct_non_event_evidence_record_count": len(non_event_evidence_ids),
        "both_classes_present": bool(positives and negatives),
        "example_ids": sorted(example["example_id"] for example in examples),
    }


def evaluate_split_groups(
    *,
    dataset: dict,
    partitions: dict,
    policy: LandslideSplitPolicy,
) -> list[dict]:
    """Assess group-level candidate partition eligibility."""

    minimum_examples = {
        "TRAINING": (policy.minimum_training_examples),
        "VALIDATION": (policy.minimum_validation_examples),
        "TEST": policy.minimum_test_examples,
    }

    minimum_incidents = {
        "TRAINING": (policy.minimum_training_positive_incidents),
        "VALIDATION": (policy.minimum_validation_positive_incidents),
        "TEST": policy.minimum_test_positive_incidents,
    }

    reports = []

    for group in dataset["groups"]:
        group_id = group["group_id"]

        partition_reports = {}

        reasons = []

        for partition in PARTITIONS:
            examples = [
                example for example in partitions[partition] if example["group_id"] == group_id
            ]

            summary = summarize_partition(examples)

            partition_reports[partition] = summary

            if summary["example_count"] < (minimum_examples[partition]):
                reasons.append(f"{partition}_INSUFFICIENT_EXAMPLES")

            if not summary["both_classes_present"]:
                reasons.append(f"{partition}_MISSING_CLASS")

            if summary["distinct_positive_incident_id_count"] < minimum_incidents[partition]:
                reasons.append(f"{partition}_INSUFFICIENT_DISTINCT_INCIDENTS")

            if summary["distinct_non_event_evidence_record_count"] < (
                policy.minimum_non_event_evidence_records_per_partition
            ):
                reasons.append(f"{partition}_INSUFFICIENT_NON_EVENT_EVIDENCE")

        reports.append(
            {
                "group_id": group_id,
                "group_contract": group["group_contract"],
                "partitions": partition_reports,
                "candidate_split_eligible": (not reasons),
                "ineligibility_reasons": reasons,
                "independent_evidence_review_completed": False,
                "training_authorized": False,
                "production_approval": False,
            }
        )

    return sorted(
        reports,
        key=lambda report: report["group_id"],
    )


def build_landslide_split_report(
    *,
    dataset: dict,
    policy: LandslideSplitPolicy,
) -> dict:
    """Generate a reproducible, purged chronological candidate split."""

    examples = validate_candidate_dataset(dataset)

    proposed, boundaries = chronological_partition(
        examples,
        policy,
    )

    exclusions = []

    retained = {partition: [] for partition in PARTITIONS}

    if boundaries:
        temporally_retained, temporal_exclusions = purge_temporal_overlap(
            proposed,
            boundaries,
        )

        retained, shared_exclusions = purge_shared_evidence(temporally_retained)

        exclusions = temporal_exclusions + shared_exclusions

    elif examples:
        exclusions = [
            make_exclusion(
                example,
                None,
                ["INSUFFICIENT_DISTINCT_FORECAST_ORIGINS"],
            )
            for example in examples
        ]

    groups = evaluate_split_groups(
        dataset=dataset,
        partitions=retained,
        policy=policy,
    )

    eligible_group_count = sum(group["candidate_split_eligible"] for group in groups)

    assignments = []

    for partition in PARTITIONS:
        for example in retained[partition]:
            assignments.append(
                {
                    "example_id": example["example_id"],
                    "group_id": example["group_id"],
                    "partition": partition,
                    "forecast_origin": example["forecast_origin"],
                }
            )

    assignments.sort(
        key=lambda assignment: (
            assignment["forecast_origin"],
            assignment["example_id"],
        )
    )

    exclusions.sort(
        key=lambda exclusion: (
            exclusion["forecast_origin"],
            exclusion["example_id"],
        )
    )

    assigned_ids = {assignment["example_id"] for assignment in assignments}

    excluded_ids = {exclusion["example_id"] for exclusion in exclusions}

    if assigned_ids.intersection(excluded_ids) or len(assignments) + len(exclusions) != len(
        examples
    ):
        raise ValueError("Candidate partition accounting mismatch")

    reason_counts = Counter(reason for exclusion in exclusions for reason in exclusion["reasons"])

    if not examples:
        status = "NO_CANDIDATE_EXAMPLES"

    elif not boundaries:
        status = "INSUFFICIENT_DISTINCT_FORECAST_ORIGINS"

    elif not eligible_group_count:
        status = "NO_ELIGIBLE_CANDIDATE_SPLIT_GROUPS"

    elif eligible_group_count < len(groups):
        status = "PARTIAL_CANDIDATE_SPLIT_ELIGIBILITY"

    else:
        status = "CANDIDATE_SPLIT_ELIGIBILITY_ESTABLISHED"

    report = {
        "split_version": SPLIT_VERSION,
        "status": status,
        "source_origin": dataset["source_origin"],
        "dataset_as_of": dataset["dataset_as_of"],
        "parent_dataset_sha256": dataset["dataset_sha256"],
        "split_policy": policy.model_dump(mode="json"),
        "chronological_boundaries": boundaries,
        "input_example_count": len(examples),
        "assigned_example_count": len(assignments),
        "excluded_example_count": len(exclusions),
        "candidate_group_count": len(groups),
        "eligible_candidate_group_count": (eligible_group_count),
        "partition_summary": {
            partition: summarize_partition(retained[partition]) for partition in PARTITIONS
        },
        "exclusion_reason_counts": dict(sorted(reason_counts.items())),
        "assignments": assignments,
        "exclusions": exclusions,
        "groups": groups,
        "chronological_boundaries_established": bool(boundaries),
        "temporal_purging_completed": bool(boundaries),
        "shared_incident_purging_completed": bool(boundaries),
        "shared_outcome_evidence_purging_completed": bool(boundaries),
        "random_shuffling_performed": False,
        "missing_values_imputed": False,
        "dataset_scaling_performed": False,
        "independent_outcome_review_completed": False,
        "model_training_authorized": False,
        "models_trained": False,
        "independent_test_evaluated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["split_report_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description=("Split candidate landslide datasets chronologically")
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    dataset = json.loads(args.dataset.read_text(encoding="utf-8-sig"))

    policy = load_landslide_split_policy(args.policy)

    report = build_landslide_split_report(
        dataset=dataset,
        policy=policy,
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
            "assignments",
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

    print(f"Landslide candidate split report: {args.output}")


if __name__ == "__main__":
    main()
