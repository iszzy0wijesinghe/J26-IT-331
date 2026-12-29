"""Tests for C3 development-model lifecycle management."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.model_lifecycle_manager import (
    ModelLifecyclePolicy,
    canonical_sha256,
    compare_candidates,
    create_candidate,
    empty_state,
    load_json,
    load_model_lifecycle_policy,
    run_model_lifecycle,
    update_lifecycle,
    verify_adaptive_report,
    verify_checksum,
    write_report,
)

START = datetime(
    2026,
    1,
    1,
    tzinfo=UTC,
)

SOURCE = "PHYSICAL_DEMO"


def make_policy(**changes):
    values = {
        "policy_version": "test-1.0.0",
        "minimum_paired_environmental_examples": 3,
        "minimum_paired_landslide_examples": 4,
        "minimum_landslide_positive_examples": 2,
        "minimum_landslide_negative_examples": 2,
        "minimum_improvement_percent": 5.0,
    }

    values.update(changes)

    return ModelLifecyclePolicy.model_validate(values)


def make_candidate(
    name,
    *,
    kind="ENVIRONMENTAL",
    source=SOURCE,
    zone_id="ZONE-01",
    sensor_id="SM-01",
    horizon_seconds=3600,
    contract_version="1.0.0",
):
    if kind == "ENVIRONMENTAL":
        identity = {
            "model_id": name,
            "model_artifact_sha256": (canonical_sha256({"artifact": name})),
            "model_contract_sha256": (canonical_sha256({"contract": name})),
            "registration_receipt_sha256": (canonical_sha256({"receipt": name})),
        }

    else:
        identity = {
            "group_id": "a" * 64,
            "model": name,
            "artifact_sha256": (canonical_sha256({"artifact": name})),
            "manifest_sha256": (canonical_sha256({"manifest": name})),
            "calibration_sha256": (canonical_sha256({"calibration": name})),
            "group_evaluation_sha256": (canonical_sha256({"evaluation": name})),
        }

        sensor_id = None

    return create_candidate(
        kind=kind,
        source_origin=source,
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        horizon_seconds=horizon_seconds,
        contract={
            "version": contract_version,
        },
        identity=identity,
        evaluated_at=START,
        references={
            "name": name,
        },
    )


def make_environmental_row(
    candidate,
    index,
    *,
    predicted=0.5,
    actual=0.3,
    start=START,
):
    origin = start + timedelta(hours=index * 2)

    target = origin + timedelta(seconds=candidate["slot"]["horizon_seconds"])

    issued_at = origin + timedelta(seconds=10)

    available_at = target + timedelta(seconds=5)

    return {
        **candidate["identity"],
        **candidate["slot"],
        "snapshot_sha256": (canonical_sha256({"snapshot": index})),
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "issued_at": issued_at.isoformat(),
        "actual_available_at": (available_at.isoformat()),
        "actual_stored_at": (available_at.isoformat()),
        "actual_observation_id": (f"OBS-{index}"),
        "actual_event_id": (f"EVENT-{index}"),
        "predicted_value": predicted,
        "actual_value": actual,
    }


def make_environmental_pairs(
    incumbent,
    challenger,
    *,
    count=3,
    old_prediction=0.5,
    new_prediction=0.31,
    start=START,
):
    rows = []

    for index in range(count):
        rows.extend(
            [
                make_environmental_row(
                    incumbent,
                    index,
                    predicted=old_prediction,
                    start=start,
                ),
                make_environmental_row(
                    challenger,
                    index,
                    predicted=new_prediction,
                    start=start,
                ),
            ]
        )

    return rows


def make_landslide_row(
    candidate,
    index,
    *,
    score,
    actual,
):
    origin = START + timedelta(hours=index * 2)

    target = origin + timedelta(seconds=candidate["slot"]["horizon_seconds"])

    return {
        **candidate["identity"],
        **candidate["slot"],
        "snapshot_sha256": (canonical_sha256({"snapshot": index})),
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "first_recorded_at": (origin + timedelta(seconds=10)).isoformat(),
        "candidate_scoring_available_at": (target + timedelta(hours=1)).isoformat(),
        "evaluation_timing_stratum": ("PROSPECTIVE"),
        "candidate_actual_outcome": actual,
        "calibrated_development_score": score,
        "outcome_catalog_id": "CATALOG-01",
        "outcome_record_ids": [f"OUTCOME-{index}"],
        "outcome_record_sha256_values": [canonical_sha256({"outcome": index})],
        "incident_ids": ([f"INCIDENT-{index}"] if actual else []),
    }


def make_adaptive_report(
    kind="ENVIRONMENTAL",
):
    report = {
        "orchestrator_version": ("adaptive-retraining-orchestrator-1.0.0"),
        "created_at": START.isoformat(),
        "kind": kind,
        "source_origin": SOURCE,
        "status": ("NO_ELIGIBLE_TRAINING_GROUPS"),
        "evaluation_policy_passed_count": 0,
        "champion_model_replaced": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["retraining_report_sha256"] = canonical_sha256(report)

    return report


def compare(
    incumbent,
    challenger,
    rows,
    **changes,
):
    return compare_candidates(
        incumbent=incumbent,
        challenger=challenger,
        rows=rows,
        start=START,
        as_of=START + timedelta(days=10),
        policy=make_policy(**changes),
    )


def test_default_policy():
    policy = load_model_lifecycle_policy()

    assert policy.policy_version == "1.0.0"

    assert policy.minimum_paired_environmental_examples == 30

    assert policy.minimum_paired_landslide_examples == 100


@pytest.mark.parametrize(
    "improvement",
    [0, -1, 101, float("nan")],
)
def test_invalid_improvement_policy(
    improvement,
):
    with pytest.raises(ValueError):
        make_policy(minimum_improvement_percent=(improvement))


def test_candidate_identity_is_deterministic():
    first = make_candidate("model-a")

    second = make_candidate("model-a")

    assert first["candidate_id"] == second["candidate_id"]


def test_candidate_horizons_are_separated():
    short = make_candidate(
        "model-a",
        horizon_seconds=1800,
    )

    long = make_candidate(
        "model-b",
        horizon_seconds=86400,
    )

    assert short["slot_id"] != long["slot_id"]


def test_candidate_sources_are_separated():
    first = make_candidate(
        "model-a",
        source="PHYSICAL_DEMO",
    )

    second = make_candidate(
        "model-a",
        source="OTHER_SOURCE",
    )

    assert first["slot_id"] != second["slot_id"]


def test_candidate_zones_are_separated():
    first = make_candidate(
        "model-a",
        zone_id="ZONE-01",
    )

    second = make_candidate(
        "model-a",
        zone_id="ZONE-02",
    )

    assert first["slot_id"] != second["slot_id"]


def test_candidate_sensors_are_separated():
    first = make_candidate(
        "model-a",
        sensor_id="SM-01",
    )

    second = make_candidate(
        "model-a",
        sensor_id="SM-02",
    )

    assert first["slot_id"] != second["slot_id"]


def test_dynamic_longer_horizon():
    candidate = make_candidate(
        "long-model",
        horizon_seconds=31_536_000,
    )

    assert candidate["slot"]["horizon_seconds"] == 31_536_000


@pytest.mark.parametrize(
    "horizon",
    [0, -1, True, 1.5],
)
def test_invalid_candidate_horizon(
    horizon,
):
    with pytest.raises(ValueError):
        make_candidate(
            "invalid-model",
            horizon_seconds=horizon,
        )


def test_environmental_challenger_improvement():
    old = make_candidate("old")

    new = make_candidate("new")

    result = compare(
        old,
        new,
        make_environmental_pairs(
            old,
            new,
        ),
    )

    assert result["status"] == "CHALLENGER_IMPROVED"

    assert result["paired_example_count"] == 3

    assert result["incumbent_loss"] == pytest.approx(0.2)

    assert result["challenger_loss"] == pytest.approx(0.01)

    assert result["improvement_percent"] == pytest.approx(95.0)

    assert result["replacement_recommended"]


def test_worse_challenger_rejected():
    old = make_candidate("old")

    new = make_candidate("new")

    result = compare(
        old,
        new,
        make_environmental_pairs(
            old,
            new,
            old_prediction=0.31,
            new_prediction=0.5,
        ),
    )

    assert result["status"] == "INCUMBENT_RETAINED"

    assert not result["replacement_recommended"]


def test_perfect_incumbent_not_replaced():
    old = make_candidate("old")

    new = make_candidate("new")

    result = compare(
        old,
        new,
        make_environmental_pairs(
            old,
            new,
            old_prediction=0.3,
            new_prediction=0.3,
        ),
    )

    assert result["incumbent_loss"] == 0.0

    assert result["improvement_percent"] is None

    assert not result["replacement_recommended"]


def test_insufficient_paired_evidence():
    old = make_candidate("old")

    new = make_candidate("new")

    result = compare(
        old,
        new,
        make_environmental_pairs(
            old,
            new,
            count=2,
        ),
    )

    assert result["status"] == "INSUFFICIENT_PAIRED_EVIDENCE"


def test_duplicate_evidence_not_counted_twice():
    old = make_candidate("old")

    new = make_candidate("new")

    rows = make_environmental_pairs(
        old,
        new,
        count=2,
    )

    result = compare(
        old,
        new,
        rows * 5,
    )

    assert result["paired_example_count"] == 2


def test_duplicate_actual_observation_not_counted():
    old = make_candidate("old")

    new = make_candidate("new")

    rows = make_environmental_pairs(
        old,
        new,
    )

    for row in rows:
        row["actual_observation_id"] = "SAME-OBSERVATION"

    result = compare(
        old,
        new,
        rows,
    )

    assert result["paired_example_count"] == 1


def test_snapshot_mismatch():
    old = make_candidate("old")

    new = make_candidate("new")

    rows = make_environmental_pairs(
        old,
        new,
    )

    for row in rows:
        if row["model_id"] == "new":
            row["snapshot_sha256"] = "b" * 64

    result = compare(
        old,
        new,
        rows,
    )

    assert result["paired_example_count"] == 0


def test_actual_value_mismatch():
    old = make_candidate("old")

    new = make_candidate("new")

    rows = make_environmental_pairs(
        old,
        new,
    )

    rows[1]["actual_value"] = 0.9

    result = compare(
        old,
        new,
        rows,
    )

    assert result["paired_example_count"] == 2


def test_modified_model_identity_excluded():
    old = make_candidate("old")

    new = make_candidate("new")

    rows = make_environmental_pairs(
        old,
        new,
    )

    rows[1]["model_artifact_sha256"] = "f" * 64

    result = compare(
        old,
        new,
        rows,
    )

    assert result["paired_example_count"] == 2


def test_late_issuance_excluded():
    old = make_candidate("old")

    new = make_candidate("new")

    rows = make_environmental_pairs(
        old,
        new,
    )

    rows[1]["issued_at"] = rows[1]["target_at"]

    result = compare(
        old,
        new,
        rows,
    )

    assert result["paired_example_count"] == 2


def test_incompatible_contract_not_replaced():
    old = make_candidate(
        "old",
        contract_version="1.0.0",
    )

    new = make_candidate(
        "new",
        contract_version="2.0.0",
    )

    result = compare(
        old,
        new,
        [],
    )

    assert result["status"] == "INCOMPATIBLE_MODEL_CONTRACT"


def test_landslide_brier_score_comparison():
    old = make_candidate(
        "old",
        kind="LANDSLIDE",
    )

    new = make_candidate(
        "new",
        kind="LANDSLIDE",
    )

    rows = []

    for index, actual in enumerate([0, 1, 0, 1]):
        rows.extend(
            [
                make_landslide_row(
                    old,
                    index,
                    score=0.5,
                    actual=actual,
                ),
                make_landslide_row(
                    new,
                    index,
                    score=(0.9 if actual else 0.1),
                    actual=actual,
                ),
            ]
        )

    result = compare(
        old,
        new,
        rows,
    )

    assert result["metric"] == "BRIER_SCORE"

    assert result["positive_example_count"] == 2

    assert result["negative_example_count"] == 2

    assert result["incumbent_loss"] == pytest.approx(0.25)

    assert result["challenger_loss"] == pytest.approx(0.01)

    assert result["replacement_recommended"]


def test_landslide_requires_positive_outcomes():
    old = make_candidate(
        "old",
        kind="LANDSLIDE",
    )

    new = make_candidate(
        "new",
        kind="LANDSLIDE",
    )

    rows = []

    for index in range(8):
        for candidate in (
            old,
            new,
        ):
            rows.append(
                make_landslide_row(
                    candidate,
                    index,
                    score=0.1,
                    actual=0,
                )
            )

    result = compare(
        old,
        new,
        rows,
    )

    assert result["status"] == "INSUFFICIENT_PAIRED_EVIDENCE"


def test_repeated_landslide_incident_excluded():
    old = make_candidate(
        "old",
        kind="LANDSLIDE",
    )

    new = make_candidate(
        "new",
        kind="LANDSLIDE",
    )

    rows = []

    for index in range(5):
        for candidate in (
            old,
            new,
        ):
            row = make_landslide_row(
                candidate,
                index,
                score=0.5,
                actual=1,
            )

            row["incident_ids"] = ["SAME-INCIDENT"]

            rows.append(row)

    result = compare(
        old,
        new,
        rows,
    )

    assert result["positive_example_count"] == 1


def test_initial_model_activation():
    candidate = make_candidate("initial")

    state = empty_state(
        "ENVIRONMENTAL",
        SOURCE,
    )

    result = update_lifecycle(
        state=state,
        candidates=[candidate],
        evidence=[],
        policy=make_policy(),
        as_of=START,
    )

    assert result["active_model_count"] == 1

    assert result["replacement_count"] == 0

    assert result["active_models"][0]["candidate_id"] == candidate["candidate_id"]


def test_challenger_is_not_automatically_activated():
    old = make_candidate("old")

    new = make_candidate("new")

    state = empty_state(
        "ENVIRONMENTAL",
        SOURCE,
    )

    update_lifecycle(
        state=state,
        candidates=[old],
        evidence=[],
        policy=make_policy(),
        as_of=START,
    )

    result = update_lifecycle(
        state=state,
        candidates=[old, new],
        evidence=[],
        policy=make_policy(),
        as_of=START + timedelta(days=1),
    )

    assert result["staged_candidate_count"] == 1

    assert result["active_models"][0]["candidate_id"] == old["candidate_id"]


def test_prospective_replacement():
    old = make_candidate("old")

    new = make_candidate("new")

    state = empty_state(
        "ENVIRONMENTAL",
        SOURCE,
    )

    update_lifecycle(
        state=state,
        candidates=[old],
        evidence=[],
        policy=make_policy(),
        as_of=START,
    )

    admitted_at = START + timedelta(days=1)

    update_lifecycle(
        state=state,
        candidates=[old, new],
        evidence=[],
        policy=make_policy(),
        as_of=admitted_at,
    )

    rows = make_environmental_pairs(
        old,
        new,
        start=admitted_at,
    )

    result = update_lifecycle(
        state=state,
        candidates=[old, new],
        evidence=rows,
        policy=make_policy(),
        as_of=START + timedelta(days=2),
    )

    assert result["replacement_count"] == 1

    assert result["active_models"][0]["candidate_id"] == new["candidate_id"]

    assert len(state["candidates"]) == 2


def test_missing_active_artifact_no_fallback():
    old = make_candidate("old")

    new = make_candidate("new")

    state = empty_state(
        "ENVIRONMENTAL",
        SOURCE,
    )

    update_lifecycle(
        state=state,
        candidates=[old],
        evidence=[],
        policy=make_policy(),
        as_of=START,
    )

    result = update_lifecycle(
        state=state,
        candidates=[new],
        evidence=[],
        policy=make_policy(),
        as_of=START + timedelta(days=1),
    )

    assert result["verified_active_model_count"] == 0

    assert result["replacement_count"] == 0

    assert result["active_models"][0]["candidate_id"] == old["candidate_id"]


def test_adaptive_report_tampering_rejected():
    report = make_adaptive_report()

    report["source_origin"] = "CHANGED"

    with pytest.raises(ValueError):
        verify_adaptive_report(
            report,
            START,
        )


@pytest.mark.parametrize(
    "kind",
    ["ENVIRONMENTAL", "LANDSLIDE"],
)
def test_empty_lifecycle_dry_run(
    tmp_path,
    kind,
):
    state_path = tmp_path / "lifecycle.sqlite3"

    result = run_model_lifecycle(
        adaptive_report=(make_adaptive_report(kind)),
        policy=make_policy(),
        state_path=state_path,
        registry_directory=(tmp_path / "registry"),
    )

    assert result["status"] == "NO_VERIFIED_MODEL_CANDIDATES"

    assert result["dry_run"]

    assert not result["state_persisted"]

    assert not state_path.exists()

    assert not result["production_approval"]


def test_persistent_state_created(
    tmp_path,
):
    state_path = tmp_path / "lifecycle.sqlite3"

    arguments = {
        "adaptive_report": (make_adaptive_report()),
        "policy": make_policy(),
        "state_path": state_path,
        "registry_directory": (tmp_path / "registry"),
    }

    first = run_model_lifecycle(
        **arguments,
        apply_development=True,
    )

    assert state_path.exists()

    assert first["state_persisted"]

    second = run_model_lifecycle(
        **arguments,
    )

    assert second["active_model_count"] == 0

    assert second["dry_run"]


def test_report_integrity(
    tmp_path,
):
    result = run_model_lifecycle(
        adaptive_report=(make_adaptive_report()),
        policy=make_policy(),
        state_path=(tmp_path / "lifecycle.sqlite3"),
        registry_directory=(tmp_path / "registry"),
    )

    verify_checksum(
        result,
        "lifecycle_report_sha256",
    )

    assert not result["model_artifacts_deserialized"]

    assert not result["automatic_warning_authorized"]


def test_lifecycle_report_not_overwritten(
    tmp_path,
):
    path = tmp_path / "report.json"

    document = {
        "status": "DEVELOPMENT",
    }

    write_report(
        path,
        document,
    )

    assert load_json(path) == document

    with pytest.raises(FileExistsError):
        write_report(
            path,
            document,
        )
