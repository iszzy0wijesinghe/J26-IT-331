"""Tests for chronological landslide candidate dataset partitioning."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_c3_landslide_dataset_builder import (
    make_documents,
    make_feature_snapshot,
)
from test_c3_landslide_outcome_adapter import (
    event_row,
    non_event_row,
)
from test_c3_landslide_target_alignment import (
    seal,
)

from components.c3_forecasting.landslide_dataset_builder import (
    build_landslide_training_dataset,
    summarize_groups,
)
from components.c3_forecasting.landslide_dataset_splitter import (
    LandslideSplitPolicy,
    build_landslide_split_report,
    load_landslide_split_policy,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def make_policy(
    **overrides,
):
    values = {
        "policy_version": "test-1.0.0",
        "training_fraction": 1 / 3,
        "validation_fraction": 1 / 3,
        "test_fraction": 1 / 3,
        "embargo_seconds": 0,
        "minimum_training_examples": 2,
        "minimum_validation_examples": 2,
        "minimum_test_examples": 2,
        "minimum_training_positive_incidents": 1,
        "minimum_validation_positive_incidents": 1,
        "minimum_test_positive_incidents": 1,
        "minimum_non_event_evidence_records_per_partition": 1,
    }

    values.update(overrides)

    return LandslideSplitPolicy.model_validate(values)


def make_balanced_dataset(
    tmp_path,
):
    """Create six controlled non-overlapping historical examples."""

    base = datetime(
        2025,
        1,
        1,
        tzinfo=UTC,
    )

    snapshots = []

    outcomes = []

    for index in range(6):
        origin = base + timedelta(days=30 * index)

        snapshots.append(make_feature_snapshot(origin))

        verified_at = (origin + timedelta(days=1)).isoformat()

        available_at = (origin + timedelta(days=2)).isoformat()

        if index % 2 == 0:
            outcomes.append(
                event_row(
                    record_id=f"EVENT-{index}",
                    incident_id=f"INCIDENT-{index}",
                    start_at=(origin + timedelta(minutes=30)).isoformat(),
                    end_at=(origin + timedelta(hours=1)).isoformat(),
                    verified_at=verified_at,
                    available_at=available_at,
                )
            )

        else:
            outcomes.append(
                non_event_row(
                    record_id=f"COVERAGE-{index}",
                    start_at=origin.isoformat(),
                    end_at=(origin + timedelta(hours=3)).isoformat(),
                    verified_at=verified_at,
                    available_at=available_at,
                )
            )

    documents = make_documents(
        tmp_path,
        snapshots=snapshots,
        outcome_rows=outcomes,
    )

    return build_landslide_training_dataset(**documents)


def split(
    dataset,
    policy=None,
):
    return build_landslide_split_report(
        dataset=dataset,
        policy=(make_policy() if policy is None else policy),
    )


def reseal_dataset(
    dataset,
):
    """Reseal deliberately modified controlled test fixtures."""

    for example in dataset["examples"]:
        seal(
            example,
            "example_sha256",
        )

    dataset["groups"] = summarize_groups(dataset["examples"])

    seal(
        dataset,
        "dataset_sha256",
    )


def test_default_split_policy():
    policy = load_landslide_split_policy()

    assert policy.training_fraction == 0.60

    assert policy.validation_fraction == 0.20

    assert policy.test_fraction == 0.20


def test_invalid_split_fractions():
    with pytest.raises(ValueError):
        make_policy(training_fraction=0.90)


def test_invalid_embargo():
    with pytest.raises(ValueError):
        make_policy(embargo_seconds=-1)


def test_balanced_chronological_split(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(dataset)

    assert report["status"] == ("CANDIDATE_SPLIT_ELIGIBILITY_ESTABLISHED")

    assert report["assigned_example_count"] == 6

    assert report["eligible_candidate_group_count"] == 1

    for partition in (
        "TRAINING",
        "VALIDATION",
        "TEST",
    ):
        assert report["partition_summary"][partition]["example_count"] == 2


def test_chronological_origin_order(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(dataset)

    training = [
        assignment["forecast_origin"]
        for assignment in report["assignments"]
        if assignment["partition"] == ("TRAINING")
    ]

    validation = [
        assignment["forecast_origin"]
        for assignment in report["assignments"]
        if assignment["partition"] == ("VALIDATION")
    ]

    test = [
        assignment["forecast_origin"]
        for assignment in report["assignments"]
        if assignment["partition"] == ("TEST")
    ]

    assert max(training) < min(validation)

    assert max(validation) < min(test)


def test_feature_history_overlap_purged(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    training_example = dataset["examples"][1]

    validation_example = dataset["examples"][2]

    origin = datetime.fromisoformat(training_example["forecast_origin"])

    validation_example["history_start"] = (origin + timedelta(hours=1)).isoformat()

    reseal_dataset(dataset)

    report = split(dataset)

    assert (
        report["exclusion_reason_counts"]["TARGET_OVERLAPS_LATER_FEATURE_HISTORY_OR_EMBARGO"] >= 1
    )


def test_late_label_availability_purged(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    dataset["examples"][0]["label_available_at"] = dataset["examples"][3]["label_available_at"]

    reseal_dataset(dataset)

    report = split(dataset)

    assert report["exclusion_reason_counts"]["LABEL_NOT_AVAILABLE_BEFORE_LATER_HISTORY_CUTOFF"] >= 1


def test_shared_incident_purged(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    first = dataset["examples"][0]

    later = dataset["examples"][2]

    later["incident_ids"] = list(first["incident_ids"])

    reseal_dataset(dataset)

    report = split(dataset)

    assert report["exclusion_reason_counts"]["INCIDENT_SHARED_ACROSS_PARTITIONS"] == 2


def test_shared_non_event_evidence_purged(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    first = dataset["examples"][1]

    later = dataset["examples"][3]

    later["outcome_record_ids"] = list(first["outcome_record_ids"])

    reseal_dataset(dataset)

    report = split(dataset)

    assert report["exclusion_reason_counts"]["OUTCOME_EVIDENCE_SHARED_ACROSS_PARTITIONS"] == 2


def test_embargo_purges_examples(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(
        dataset,
        policy=make_policy(embargo_seconds=40 * 86400),
    )

    assert report["excluded_example_count"] > 0


def test_insufficient_example_policy(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(
        dataset,
        policy=make_policy(minimum_training_examples=10),
    )

    assert report["eligible_candidate_group_count"] == 0

    assert "TRAINING_INSUFFICIENT_EXAMPLES" in (report["groups"][0]["ineligibility_reasons"])


def test_distinct_incident_requirement(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(
        dataset,
        policy=make_policy(minimum_test_positive_incidents=2),
    )

    assert report["eligible_candidate_group_count"] == 0

    assert "TEST_INSUFFICIENT_DISTINCT_INCIDENTS" in (report["groups"][0]["ineligibility_reasons"])


def test_non_event_evidence_requirement(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(
        dataset,
        policy=make_policy(minimum_non_event_evidence_records_per_partition=2),
    )

    assert report["eligible_candidate_group_count"] == 0

    assert "TEST_INSUFFICIENT_NON_EVENT_EVIDENCE" in (report["groups"][0]["ineligibility_reasons"])


def test_insufficient_forecast_origins(
    tmp_path,
):
    documents = make_documents(tmp_path)

    dataset = build_landslide_training_dataset(**documents)

    report = split(dataset)

    assert report["status"] == ("INSUFFICIENT_DISTINCT_FORECAST_ORIGINS")

    assert report["assigned_example_count"] == 0


def test_empty_candidate_dataset(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        snapshots=[make_feature_snapshot(include_zone=False)],
    )

    dataset = build_landslide_training_dataset(**documents)

    report = split(dataset)

    assert report["status"] == ("NO_CANDIDATE_EXAMPLES")

    assert report["eligible_candidate_group_count"] == 0


def test_modified_dataset_rejected(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    dataset["candidate_example_count"] = 100

    with pytest.raises(ValueError):
        split(dataset)


def test_dataset_not_modified(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    original = deepcopy(dataset)

    split(dataset)

    assert dataset == original


def test_split_report_checksum(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(dataset)

    checksum = report.pop("split_report_sha256")

    assert checksum == canonical_sha256(report)


def test_deterministic_split(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    first = split(dataset)

    second = split(dataset)

    assert first == second


def test_no_model_training_authorization(
    tmp_path,
):
    dataset = make_balanced_dataset(tmp_path)

    report = split(dataset)

    assert report["eligible_candidate_group_count"] == 1

    assert report["model_training_authorized"] is False

    assert report["independent_test_evaluated"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
