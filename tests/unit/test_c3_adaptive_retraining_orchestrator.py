"""Tests for persistent C3 adaptive development retraining."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_c3_landslide_dataset_splitter import (
    make_balanced_dataset,
    reseal_dataset,
)
from test_c3_landslide_ml_training import (
    make_ml_config,
    make_split_policy,
)

from components.c3_forecasting import (
    adaptive_retraining_orchestrator as adaptive,
)
from components.c3_forecasting.landslide_dataset_splitter import (
    build_landslide_split_report,
)
from components.c3_forecasting.landslide_independent_evaluator import (
    LandslideEvaluationConfig,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

NOW = datetime(
    2026,
    12,
    1,
    tzinfo=UTC,
)


def policy(**overrides):

    settings = {
        "minimum_new_development_examples": 1,
        "minimum_seconds_between_attempts": 0,
    }

    settings.update(overrides)

    return adaptive.AdaptiveRetrainingPolicy(**settings)


def make_evidence(**overrides):

    values = {
        "kind": adaptive.ENVIRONMENTAL,
        "source_origin": "SYNTHETIC",
        "dataset_sha256": "a" * 64,
        "split_sha256": "b" * 64,
        "configuration_sha256": "c" * 64,
        "development_fingerprint": "d" * 64,
        "development_hashes": (
            "evidence-01",
            "evidence-02",
        ),
        "eligible_group_count": 1,
        "development_provenance": ("development-observation",),
        "holdout_start": "2025-01-01T00:00:00+00:00",
        "holdout_end": "2025-01-02T00:00:00+00:00",
        "holdout_provenance": ("test-observation",),
    }

    values.update(overrides)

    return adaptive.PreparedEvidence(**values)


def claim(
    tmp_path,
    evidence=None,
    configuration=None,
    execute=True,
    now=NOW,
):

    return adaptive.claim_attempt(
        history_path=tmp_path / "history.sqlite3",
        evidence=(evidence if evidence is not None else make_evidence()),
        policy=(configuration if configuration is not None else policy()),
        now=now,
        execute=execute,
    )


def finish(
    tmp_path,
    evidence=None,
    status="COMPLETED_TEST_ATTEMPT",
):

    adaptive.finish_attempt(
        history_path=tmp_path / "history.sqlite3",
        evidence=(evidence if evidence is not None else make_evidence()),
        report={
            "status": status,
        },
    )


def reserve(
    tmp_path,
    evidence=None,
):

    return adaptive.reserve_holdout(
        history_path=tmp_path / "history.sqlite3",
        evidence=(evidence if evidence is not None else make_evidence()),
    )


def make_new_evidence(
    **overrides,
):

    values = {
        "development_fingerprint": "f" * 64,
        "development_hashes": (
            "evidence-01",
            "evidence-02",
            "evidence-03",
        ),
    }

    values.update(overrides)

    return replace(
        make_evidence(),
        **values,
    )


def test_default_policy():

    result = adaptive.load_adaptive_retraining_policy()

    assert result.environmental_training_enabled
    assert result.landslide_training_enabled
    assert result.minimum_new_development_examples == 20
    assert result.minimum_seconds_between_attempts == 86400
    assert result.evaluate_fresh_holdout


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "minimum_new_development_examples": 0,
        },
        {
            "minimum_new_development_examples": -1,
        },
        {
            "minimum_new_development_examples": True,
        },
        {
            "minimum_seconds_between_attempts": -1,
        },
        {
            "unknown_setting": 10,
        },
    ],
)
def test_invalid_policy(overrides):

    with pytest.raises(ValueError):
        adaptive.AdaptiveRetrainingPolicy(**overrides)


def test_missing_value_normalization():

    assert adaptive.normalize_model_value(float("nan")) is None

    assert adaptive.normalize_model_value(0) == 0.0


def test_infinite_model_value_rejected():

    with pytest.raises(ValueError):
        adaptive.normalize_model_value(float("inf"))


def test_no_eligible_training_groups(tmp_path):

    evidence = make_evidence(
        eligible_group_count=0,
    )

    status, count = claim(
        tmp_path,
        evidence=evidence,
    )

    assert status == ("NO_ELIGIBLE_TRAINING_GROUPS")

    assert count == 0

    assert not (tmp_path / "history.sqlite3").exists()


def test_disabled_training(tmp_path):

    status, _ = claim(
        tmp_path,
        configuration=policy(
            environmental_training_enabled=False,
        ),
    )

    assert status == ("TRAINING_DISABLED_BY_POLICY")


def test_disabled_landslide_training(tmp_path):

    status, _ = claim(
        tmp_path,
        evidence=make_evidence(
            kind=adaptive.LANDSLIDE,
        ),
        configuration=policy(
            landslide_training_enabled=False,
        ),
    )

    assert status == ("TRAINING_DISABLED_BY_POLICY")


def test_dry_run_does_not_create_history(tmp_path):

    status, count = claim(
        tmp_path,
        execute=False,
    )

    assert status == ("READY_FOR_INITIAL_DEVELOPMENT_TRAINING")

    assert count == 2

    assert not (tmp_path / "history.sqlite3").exists()


def test_initial_training_claim(tmp_path):

    status, count = claim(
        tmp_path,
    )

    assert status == ("TRAINING_ATTEMPT_CLAIMED")

    assert count == 2

    assert (tmp_path / "history.sqlite3").is_file()


def test_active_attempt_blocks_next_attempt(tmp_path):

    claim(tmp_path)

    status, _ = claim(
        tmp_path,
    )

    assert status == ("TRAINING_ATTEMPT_IN_PROGRESS")


def test_duplicate_training_prevented(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    status, count = claim(
        tmp_path,
    )

    assert status == ("DEVELOPMENT_EVIDENCE_ALREADY_ATTEMPTED")

    assert count == 0


def test_report_regeneration_not_new_evidence(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    regenerated = make_evidence(
        dataset_sha256="1" * 64,
        split_sha256="2" * 64,
    )

    status, _ = claim(
        tmp_path,
        evidence=regenerated,
    )

    assert status == ("DEVELOPMENT_EVIDENCE_ALREADY_ATTEMPTED")


def test_new_development_evidence(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    status, count = claim(
        tmp_path,
        evidence=make_new_evidence(),
    )

    assert status == ("TRAINING_ATTEMPT_CLAIMED")

    assert count == 1


def test_insufficient_new_evidence(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    status, count = claim(
        tmp_path,
        evidence=make_new_evidence(),
        configuration=policy(
            minimum_new_development_examples=2,
        ),
    )

    assert status == ("INSUFFICIENT_NEW_DEVELOPMENT_EVIDENCE")

    assert count == 1


def test_cooldown_enforced(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    status, _ = claim(
        tmp_path,
        evidence=make_new_evidence(),
        configuration=policy(
            minimum_seconds_between_attempts=3600,
        ),
        now=NOW + timedelta(seconds=15),
    )

    assert status == ("RETRAINING_COOLDOWN_ACTIVE")


def test_completed_cooldown_allows_training(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    status, _ = claim(
        tmp_path,
        evidence=make_new_evidence(),
        configuration=policy(
            minimum_seconds_between_attempts=3600,
        ),
        now=NOW + timedelta(hours=2),
    )

    assert status == ("TRAINING_ATTEMPT_CLAIMED")


def test_configuration_only_change_not_enough(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    changed = make_evidence(
        configuration_sha256="9" * 64,
        development_fingerprint="8" * 64,
    )

    status, _ = claim(
        tmp_path,
        evidence=changed,
    )

    assert status == ("INSUFFICIENT_NEW_DEVELOPMENT_EVIDENCE")


def test_configuration_only_retraining_enabled(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    changed = make_evidence(
        configuration_sha256="9" * 64,
        development_fingerprint="8" * 64,
    )

    status, count = claim(
        tmp_path,
        evidence=changed,
        configuration=policy(
            allow_configuration_only_retraining=True,
        ),
    )

    assert status == ("TRAINING_ATTEMPT_CLAIMED")

    assert count == 0


def test_environmental_and_landslide_streams_separated(
    tmp_path,
):

    claim(tmp_path)

    status, _ = claim(
        tmp_path,
        evidence=make_evidence(
            kind=adaptive.LANDSLIDE,
        ),
    )

    assert status == ("TRAINING_ATTEMPT_CLAIMED")


def test_source_streams_separated(tmp_path):

    claim(tmp_path)

    status, _ = claim(
        tmp_path,
        evidence=make_evidence(
            source_origin="SIMULATED",
        ),
    )

    assert status == ("TRAINING_ATTEMPT_CLAIMED")


def test_failed_attempt_not_repeated(tmp_path):

    claim(tmp_path)

    finish(
        tmp_path,
        status="RETRAINING_EXECUTION_FAILED",
    )

    status, _ = claim(
        tmp_path,
    )

    assert status == ("DEVELOPMENT_EVIDENCE_ALREADY_ATTEMPTED")


def test_fresh_holdout_reservation(tmp_path):

    claim(tmp_path)

    assert reserve(tmp_path) == ("FRESH_HOLDOUT_RESERVED")


def test_same_holdout_cannot_be_reserved_twice(
    tmp_path,
):

    claim(tmp_path)

    reserve(tmp_path)

    assert reserve(tmp_path) == ("HOLDOUT_ALREADY_RESERVED")


def test_holdout_time_overlap_rejected(tmp_path):

    claim(tmp_path)

    reserve(tmp_path)

    finish(tmp_path)

    evidence = make_new_evidence()

    claim(
        tmp_path,
        evidence=evidence,
    )

    assert reserve(
        tmp_path,
        evidence=evidence,
    ) == ("HOLDOUT_TIME_WINDOW_NOT_FRESH")


def test_repeated_holdout_provenance_rejected(
    tmp_path,
):

    claim(tmp_path)

    reserve(tmp_path)

    finish(tmp_path)

    evidence = make_new_evidence(
        holdout_start="2025-02-01T00:00:00+00:00",
        holdout_end="2025-02-02T00:00:00+00:00",
    )

    claim(
        tmp_path,
        evidence=evidence,
    )

    assert reserve(
        tmp_path,
        evidence=evidence,
    ) == ("HOLDOUT_OUTCOME_EVIDENCE_REUSED")


def test_fresh_holdout_after_previous_attempt(
    tmp_path,
):

    claim(tmp_path)

    reserve(tmp_path)

    finish(tmp_path)

    evidence = make_new_evidence(
        holdout_start="2025-02-01T00:00:00+00:00",
        holdout_end="2025-02-02T00:00:00+00:00",
        holdout_provenance=("new-test-observation",),
    )

    claim(
        tmp_path,
        evidence=evidence,
    )

    assert reserve(
        tmp_path,
        evidence=evidence,
    ) == ("FRESH_HOLDOUT_RESERVED")


def test_holdout_overlaps_development_evidence(
    tmp_path,
):

    evidence = make_evidence(
        holdout_provenance=("development-observation",),
    )

    claim(
        tmp_path,
        evidence=evidence,
    )

    assert reserve(
        tmp_path,
        evidence=evidence,
    ) == ("HOLDOUT_OVERLAPS_DEVELOPMENT_EVIDENCE")


def test_holdout_requires_active_attempt(tmp_path):

    claim(tmp_path)

    finish(tmp_path)

    with pytest.raises(ValueError):
        reserve(tmp_path)


def test_missing_monitoring_report():

    signal = adaptive.read_monitoring_signal(
        kind=adaptive.LANDSLIDE,
        source_origin="SYNTHETIC",
        report=None,
        as_of=NOW,
    )

    assert not signal["monitor_available"]

    assert not signal["performance_review_requested"]


def make_monitor_report(
    **overrides,
):

    report = {
        "monitor_version": ("landslide-performance-monitor-1.0.0"),
        "source_origin": "SYNTHETIC",
        "monitored_as_of": NOW.isoformat(),
        "retraining_review_requested": True,
    }

    report.update(overrides)

    report["performance_report_sha256"] = canonical_sha256(report)

    return report


def test_performance_review_signal():

    signal = adaptive.read_monitoring_signal(
        kind=adaptive.LANDSLIDE,
        source_origin="SYNTHETIC",
        report=make_monitor_report(),
        as_of=NOW,
    )

    assert signal["monitor_available"]

    assert signal["performance_review_requested"]


def test_future_monitoring_report_rejected():

    report = make_monitor_report(
        monitored_as_of=(NOW + timedelta(days=1)).isoformat(),
    )

    with pytest.raises(ValueError):
        adaptive.read_monitoring_signal(
            kind=adaptive.LANDSLIDE,
            source_origin="SYNTHETIC",
            report=report,
            as_of=NOW,
        )


def test_monitoring_source_mismatch():

    with pytest.raises(ValueError):
        adaptive.read_monitoring_signal(
            kind=adaptive.LANDSLIDE,
            source_origin="PHYSICAL_DEMO",
            report=make_monitor_report(),
            as_of=NOW,
        )


def test_modified_monitoring_report_rejected():

    report = make_monitor_report()

    report["retraining_review_requested"] = False

    with pytest.raises(ValueError):
        adaptive.read_monitoring_signal(
            kind=adaptive.LANDSLIDE,
            source_origin="SYNTHETIC",
            report=report,
            as_of=NOW,
        )


@pytest.fixture
def landslide_documents(tmp_path):

    dataset = make_balanced_dataset(
        tmp_path,
    )

    # Deliberately separable synthetic features.
    # This fixture tests software behaviour only.

    for example in dataset["examples"]:
        value = 0.10 if example["candidate_label"] == 0 else 0.90

        for name in example["features"]:
            if example["features"][name] is not None:
                example["features"][name] = value

    reseal_dataset(dataset)

    split = build_landslide_split_report(
        dataset=dataset,
        policy=make_split_policy(),
    )

    return dataset, split


def execute_landslide(
    tmp_path,
    documents,
    execute=True,
    confirm=True,
):

    dataset, split = documents

    return adaptive.run_adaptive_retraining(
        kind=adaptive.LANDSLIDE,
        dataset=dataset,
        split=split,
        source_origin=dataset["source_origin"],
        policy=policy(),
        history_path=(tmp_path / "history.sqlite3"),
        output_root=(tmp_path / "models"),
        execute_development=execute,
        confirm_holdout_history_reviewed=confirm,
        ml_config=make_ml_config(),
        evaluation_config=LandslideEvaluationConfig(
            minimum_test_examples=2,
            minimum_test_examples_per_class=1,
            minimum_calibration_examples=2,
            minimum_calibration_examples_per_class=1,
        ),
    )


def test_actual_landslide_dry_run(
    tmp_path,
    landslide_documents,
):

    result = execute_landslide(
        tmp_path,
        landslide_documents,
        execute=False,
    )

    assert result["status"] == ("READY_FOR_INITIAL_DEVELOPMENT_TRAINING")

    assert not result["models_trained"]

    assert not (tmp_path / "models").exists()


def test_actual_landslide_training_and_evaluation(
    tmp_path,
    landslide_documents,
):

    result = execute_landslide(
        tmp_path,
        landslide_documents,
    )

    assert result["models_trained"]

    assert result["selected_candidate_count"] > 0

    assert result["holdout_reservation_status"] == ("FRESH_HOLDOUT_RESERVED")

    assert result["independent_evaluation_attempted"]

    assert Path(result["training_report_path"]).is_file()

    assert Path(result["evaluation_report_path"]).is_file()

    assert not result["champion_model_replaced"]

    assert not result["production_approval"]


def test_actual_duplicate_retraining_prevented(
    tmp_path,
    landslide_documents,
):

    execute_landslide(
        tmp_path,
        landslide_documents,
    )

    repeated = execute_landslide(
        tmp_path,
        landslide_documents,
    )

    assert repeated["status"] == ("DEVELOPMENT_EVIDENCE_ALREADY_ATTEMPTED")

    assert not repeated["models_trained"]


def test_holdout_history_acknowledgement_required(
    tmp_path,
    landslide_documents,
):

    result = execute_landslide(
        tmp_path,
        landslide_documents,
        confirm=False,
    )

    assert result["status"] == ("CANDIDATES_AWAITING_HOLDOUT_HISTORY_REVIEW")

    assert result["models_trained"]

    assert not result["independent_evaluation_attempted"]


def test_landslide_dataset_cutoff_not_training_identity(
    landslide_documents,
):

    dataset, split = landslide_documents

    original = adaptive.prepare_evidence(
        kind=adaptive.LANDSLIDE,
        dataset=dataset,
        split=split,
        ml_config=make_ml_config(),
    )

    revised = deepcopy(dataset)

    revised["dataset_as_of"] = (
        adaptive.timestamp(revised["dataset_as_of"]) + timedelta(seconds=10)
    ).isoformat()

    reseal_dataset(revised)

    revised_split = build_landslide_split_report(
        dataset=revised,
        policy=make_split_policy(),
    )

    regenerated = adaptive.prepare_evidence(
        kind=adaptive.LANDSLIDE,
        dataset=revised,
        split=revised_split,
        ml_config=make_ml_config(),
    )

    assert original.dataset_sha256 != (regenerated.dataset_sha256)

    assert original.development_fingerprint == (regenerated.development_fingerprint)


def test_landslide_test_feature_change_not_training_trigger(
    landslide_documents,
):

    dataset, split = landslide_documents

    original = adaptive.prepare_evidence(
        kind=adaptive.LANDSLIDE,
        dataset=dataset,
        split=split,
        ml_config=make_ml_config(),
    )

    revised = deepcopy(dataset)

    test_ids = {row["example_id"] for row in split["assignments"] if row["partition"] == "TEST"}

    for row in revised["examples"]:
        if row["example_id"] in test_ids:
            for name in row["features"]:
                if row["features"][name] is not None:
                    row["features"][name] = 0.45

    reseal_dataset(revised)

    revised_split = build_landslide_split_report(
        dataset=revised,
        policy=make_split_policy(),
    )

    regenerated = adaptive.prepare_evidence(
        kind=adaptive.LANDSLIDE,
        dataset=revised,
        split=revised_split,
        ml_config=make_ml_config(),
    )

    assert original.development_fingerprint == (regenerated.development_fingerprint)


def test_source_mismatch_rejected(
    tmp_path,
    landslide_documents,
):

    dataset, split = landslide_documents

    wrong_source = "SIMULATED" if dataset["source_origin"] != "SIMULATED" else "PHYSICAL_DEMO"

    with pytest.raises(ValueError):
        adaptive.run_adaptive_retraining(
            kind=adaptive.LANDSLIDE,
            dataset=dataset,
            split=split,
            source_origin=wrong_source,
            policy=policy(),
            history_path=(tmp_path / "history.sqlite3"),
            output_root=(tmp_path / "models"),
        )


def test_adaptive_report_checksum(
    tmp_path,
    landslide_documents,
):

    report = execute_landslide(
        tmp_path,
        landslide_documents,
        execute=False,
    )

    payload = dict(report)

    expected = payload.pop("retraining_report_sha256")

    assert canonical_sha256(payload) == expected


def test_no_automatic_operational_approval(
    tmp_path,
    landslide_documents,
):

    report = execute_landslide(
        tmp_path,
        landslide_documents,
    )

    for field in (
        "champion_model_replaced",
        "operational_models_registered",
        "forecasting_authorized",
        "automatic_warning_authorized",
        "production_approval",
    ):
        assert not report[field]


def test_actual_environmental_pipeline_empty_dataset(tmp_path):
    """Verify the real environmental configuration integration."""

    from components.c3_forecasting.environmental_ml_config import (
        load_environmental_ml_config,
    )
    from components.c3_forecasting.operational_dataset_builder import (
        OperationalDatasetConfig,
        build_operational_dataset,
    )
    from components.c3_forecasting.operational_dataset_splitter import (
        build_operational_dataset_split,
    )
    from components.c3_forecasting.sensor_registry import (
        SensorRegistry,
    )
    from shared.enums.domain import SourceOrigin

    start = datetime(
        2025,
        1,
        1,
        tzinfo=UTC,
    )

    dataset_config = OperationalDatasetConfig(
        source_origin=SourceOrigin.SYNTHETIC,
        start_time=start,
        end_time=start + timedelta(hours=6),
        label_cutoff=start + timedelta(hours=7),
        origin_stride_seconds=1800,
        horizons_seconds=(1800, 3600),
    )

    dataset = build_operational_dataset(
        records=[],
        registry=SensorRegistry(),
        config=dataset_config,
    )

    split = build_operational_dataset_split(
        dataset=dataset,
    )

    ml_configuration = load_environmental_ml_config()

    result = adaptive.run_adaptive_retraining(
        kind=adaptive.ENVIRONMENTAL,
        dataset=dataset,
        split=split,
        source_origin="SYNTHETIC",
        policy=policy(),
        history_path=(tmp_path / "environmental_history.sqlite3"),
        output_root=(tmp_path / "environmental_models"),
        execute_development=False,
        ml_config=ml_configuration,
    )

    assert result["kind"] == (adaptive.ENVIRONMENTAL)

    assert result["source_origin"] == ("SYNTHETIC")

    assert result["status"] == ("NO_ELIGIBLE_TRAINING_GROUPS")

    assert result["eligible_training_group_count"] == 0

    assert result["development_example_count"] == 0

    assert len(result["configuration_sha256"]) == 64

    assert len(result["development_fingerprint"]) == 64

    assert not result["models_trained"]

    assert not result["production_approval"]

    assert not (tmp_path / "environmental_history.sqlite3").exists()

    assert not (tmp_path / "environmental_models").exists()
