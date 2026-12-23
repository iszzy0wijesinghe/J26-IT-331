"""Unit tests for candidate landslide training datasets."""

from datetime import timedelta

import pytest
from test_c3_landslide_outcome_adapter import (
    event_row,
    import_rows,
    non_event_row,
)
from test_c3_landslide_target_alignment import (
    EVENT_ORIGIN,
    NON_EVENT_ORIGIN,
    align,
    make_snapshot,
    seal,
)

from components.c3_forecasting.landslide_dataset_builder import (
    build_landslide_training_dataset,
    validate_feature_value,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def make_feature_snapshot(
    origin=EVENT_ORIGIN,
    *,
    features=None,
    include_zone=True,
):
    snapshot = make_snapshot(
        origin,
        include_zone=include_zone,
    )

    snapshot["history_start"] = (origin - timedelta(days=7)).isoformat()

    snapshot["readiness_policy_sha256"] = "c" * 64

    snapshot["feature_config_sha256"] = "d" * 64

    snapshot["cross_sensor_config_sha256"] = "e" * 64

    if features is not None and include_zone:
        snapshot["zone_feature_rows"][0]["features"] = features

    seal(
        snapshot,
        "snapshot_sha256",
    )

    return snapshot


def make_documents(
    tmp_path,
    *,
    snapshots=None,
    outcome_rows=None,
    horizons=None,
):
    if snapshots is None:
        snapshots = [
            make_feature_snapshot(),
            make_feature_snapshot(NON_EVENT_ORIGIN),
        ]

    if outcome_rows is None:
        outcome_rows = [
            event_row(),
            non_event_row(),
        ]

    outcomes = import_rows(
        tmp_path,
        outcome_rows,
    )

    alignment = align(
        snapshots=snapshots,
        outcome_report=outcomes,
        horizons=horizons,
    )

    return {
        "alignment_report": alignment,
        "outcome_report": outcomes,
        "snapshots": snapshots,
    }


def test_candidate_dataset_available(
    tmp_path,
):
    report = build_landslide_training_dataset(**make_documents(tmp_path))

    assert report["status"] == ("CANDIDATE_DATASET_AVAILABLE")

    assert report["candidate_example_count"] == 2

    assert report["candidate_positive_count"] == 1

    assert report["candidate_negative_count"] == 1


def test_unknown_outcome_excluded(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        outcome_rows=[event_row()],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["candidate_example_count"] == 1

    assert report["exclusion_counts"]["UNKNOWN_OR_PENDING_OUTCOME"] == 1


def test_zero_feature_preserved(
    tmp_path,
):
    snapshots = [
        make_feature_snapshot(
            features={
                "rainfall": 0.0,
                "soil_moisture": 0.30,
            }
        ),
    ]

    documents = make_documents(
        tmp_path,
        snapshots=snapshots,
    )

    report = build_landslide_training_dataset(**documents)

    assert report["examples"][0]["features"]["rainfall"] == 0.0


def test_missing_feature_preserved(
    tmp_path,
):
    snapshots = [
        make_feature_snapshot(
            features={
                "rainfall": None,
                "soil_moisture": 0.30,
            }
        ),
    ]

    documents = make_documents(
        tmp_path,
        snapshots=snapshots,
    )

    report = build_landslide_training_dataset(**documents)

    row = report["examples"][0]

    assert row["features"]["rainfall"] is None

    assert row["missing_feature_count"] == 1


def test_all_features_missing_excluded(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        snapshots=[
            make_feature_snapshot(
                features={
                    "rainfall": None,
                    "soil_moisture": None,
                }
            )
        ],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["candidate_example_count"] == 0

    assert report["exclusion_counts"]["ALL_FEATURE_VALUES_MISSING"] == 1


@pytest.mark.parametrize(
    "value",
    [
        True,
        "0.25",
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_feature_value(value):
    with pytest.raises(ValueError):
        validate_feature_value(value)


def test_explicit_feature_selection(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        snapshots=[
            make_feature_snapshot(
                features={
                    "rainfall": 12.0,
                    "soil_moisture": 0.65,
                }
            )
        ],
    )

    report = build_landslide_training_dataset(
        **documents,
        feature_names=["soil_moisture"],
    )

    assert report["examples"][0]["features"] == {
        "soil_moisture": 0.65,
    }


def test_missing_selected_feature(
    tmp_path,
):
    documents = make_documents(tmp_path)

    report = build_landslide_training_dataset(
        **documents,
        feature_names=["unavailable_feature"],
    )

    assert report["candidate_example_count"] == 0

    assert report["exclusion_counts"]["SELECTED_FEATURE_MISSING"] == 2


def test_outcome_field_rejected(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        snapshots=[
            make_feature_snapshot(
                features={
                    "soil_moisture": 0.40,
                    "candidate_label": 1,
                }
            )
        ],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["candidate_example_count"] == 0

    assert report["exclusion_counts"]["OUTCOME_DERIVED_FEATURE_REJECTED"] == 1


def test_missing_history_boundary(
    tmp_path,
):
    snapshot = make_feature_snapshot()

    snapshot.pop("history_start")

    seal(
        snapshot,
        "snapshot_sha256",
    )

    documents = make_documents(
        tmp_path,
        snapshots=[snapshot],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["exclusion_counts"]["FEATURE_HISTORY_BOUNDARY_MISSING"] == 1


def test_missing_configuration_identity(
    tmp_path,
):
    snapshot = make_feature_snapshot()

    snapshot.pop("cross_sensor_config_sha256")

    seal(
        snapshot,
        "snapshot_sha256",
    )

    documents = make_documents(
        tmp_path,
        snapshots=[snapshot],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["exclusion_counts"]["FEATURE_CONFIGURATION_IDENTITY_MISSING"] == 1


def test_configuration_group_separation(
    tmp_path,
):
    first = make_feature_snapshot()

    second = make_feature_snapshot(NON_EVENT_ORIGIN)

    second["feature_config_sha256"] = "f" * 64

    seal(
        second,
        "snapshot_sha256",
    )

    documents = make_documents(
        tmp_path,
        snapshots=[
            first,
            second,
        ],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["candidate_group_count"] == 2

    assert report["groups_with_both_classes_count"] == 0


def test_dynamic_horizon_groups(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        horizons=[
            10800,
            86400,
        ],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["candidate_group_count"] == 2

    assert report["candidate_example_count"] == 4

    assert report["distinct_positive_incident_id_count"] == 1


def test_event_provenance_preserved(
    tmp_path,
):
    report = build_landslide_training_dataset(**make_documents(tmp_path))

    positive = next(row for row in report["examples"] if row["candidate_label"] == 1)

    assert positive["incident_ids"] == ["INCIDENT-001"]

    assert positive["outcome_record_ids"] == ["RECORD-001"]

    assert positive["outcome_record_sha256_values"]


def test_modified_alignment_rejected(
    tmp_path,
):
    documents = make_documents(tmp_path)

    documents["alignment_report"]["candidate_positive_count"] = 100

    with pytest.raises(ValueError):
        build_landslide_training_dataset(**documents)


def test_resealed_incorrect_alignment_rejected(
    tmp_path,
):
    documents = make_documents(tmp_path)

    alignment = documents["alignment_report"]

    alignment["candidate_positive_count"] = 100

    seal(
        alignment,
        "alignment_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="Rebuilt",
    ):
        build_landslide_training_dataset(**documents)


def test_empty_dataset(
    tmp_path,
):
    documents = make_documents(
        tmp_path,
        snapshots=[make_feature_snapshot(include_zone=False)],
    )

    report = build_landslide_training_dataset(**documents)

    assert report["status"] == ("NO_HISTORICAL_ALIGNMENT_ROWS")

    assert report["candidate_example_count"] == 0


def test_dataset_checksum(
    tmp_path,
):
    report = build_landslide_training_dataset(**make_documents(tmp_path))

    checksum = report.pop("dataset_sha256")

    assert checksum == canonical_sha256(report)


def test_dataset_determinism(
    tmp_path,
):
    documents = make_documents(tmp_path)

    first = build_landslide_training_dataset(**documents)

    second = build_landslide_training_dataset(**documents)

    assert first == second


def test_no_automatic_training_authorization(
    tmp_path,
):
    report = build_landslide_training_dataset(**make_documents(tmp_path))

    assert report["model_training_authorized"] is False

    assert report["models_trained"] is False

    assert report["missing_values_imputed"] is False

    assert report["chronological_split_completed"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
