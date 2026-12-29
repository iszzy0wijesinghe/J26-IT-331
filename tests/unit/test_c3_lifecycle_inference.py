"""Tests for lifecycle-aware C3 development inference."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting import (
    landslide_live_inference,
    lifecycle_inference,
    operational_ml_inference,
)
from components.c3_forecasting.lifecycle_inference import (
    LifecycleInferenceConfig,
    build_inference_plan,
    check_snapshot_time,
    load_lifecycle_inference_config,
    read_committed_state,
)
from components.c3_forecasting.model_lifecycle_manager import (
    ModelLifecyclePolicy,
    canonical_sha256,
    create_candidate,
    empty_state,
    update_lifecycle,
    verify_checksum,
)

START = datetime(
    2026,
    1,
    1,
    tzinfo=UTC,
)

SOURCE = "PHYSICAL_DEMO"


def make_config(**changes):
    values = {
        "policy_version": "test-1.0.0",
        "maximum_snapshot_age_seconds": 3600,
        "minimum_remaining_lead_seconds": 60,
        "include_challenger_forecasts": True,
    }

    values.update(changes)

    return LifecycleInferenceConfig.model_validate(values)


def make_candidate(
    name,
    *,
    horizon=3600,
    contract="1.0.0",
    kind="ENVIRONMENTAL",
):
    if kind == "ENVIRONMENTAL":
        identity = {
            "model_id": name,
            "model_artifact_sha256": (canonical_sha256({"artifact": name})),
            "registration_receipt_sha256": (canonical_sha256({"receipt": name})),
            "model_contract_sha256": (canonical_sha256({"contract": name})),
        }

        sensor_id = "SM-01"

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
        source_origin=SOURCE,
        zone_id="ZONE-01",
        sensor_instance_id=sensor_id,
        horizon_seconds=horizon,
        contract={
            "configuration": contract,
        },
        identity=identity,
        evaluated_at=START,
        references={
            "name": name,
        },
    )


def make_lifecycle(
    *,
    kind="ENVIRONMENTAL",
    include_challenger=True,
    challenger_contract="1.0.0",
):
    incumbent = make_candidate(
        "incumbent",
        kind=kind,
    )

    challenger = make_candidate(
        "challenger",
        kind=kind,
        contract=challenger_contract,
    )

    state = empty_state(
        kind,
        SOURCE,
    )

    policy = ModelLifecyclePolicy(
        policy_version="test-1.0.0",
    )

    update_lifecycle(
        state=state,
        candidates=[incumbent],
        evidence=[],
        policy=policy,
        as_of=START,
    )

    if include_challenger:
        update_lifecycle(
            state=state,
            candidates=[
                incumbent,
                challenger,
            ],
            evidence=[],
            policy=policy,
            as_of=START + timedelta(minutes=5),
        )

    return (
        state,
        incumbent,
        challenger,
    )


def make_plan(
    state,
    candidates,
    *,
    origin=None,
    as_of=None,
    config=None,
):
    if origin is None:
        origin = START + timedelta(minutes=10)

    if as_of is None:
        as_of = origin + timedelta(seconds=30)

    return build_inference_plan(
        state=state,
        verified_candidates=candidates,
        forecast_origin=origin,
        as_of=as_of,
        config=(config or make_config()),
    )


def test_default_configuration():
    config = load_lifecycle_inference_config()

    assert config.policy_version == "1.0.0"

    assert config.maximum_snapshot_age_seconds == 3600

    assert config.include_challenger_forecasts


@pytest.mark.parametrize(
    "age",
    [0, -1, True, 1.5],
)
def test_invalid_snapshot_age(age):
    with pytest.raises(ValueError):
        make_config(maximum_snapshot_age_seconds=age)


def test_recent_snapshot():
    snapshot = {
        "forecast_origin": START.isoformat(),
    }

    assert (
        check_snapshot_time(
            snapshot=snapshot,
            as_of=START + timedelta(seconds=10),
            config=make_config(),
        )
        == []
    )


def test_stale_snapshot():
    snapshot = {
        "forecast_origin": START.isoformat(),
    }

    issues = check_snapshot_time(
        snapshot=snapshot,
        as_of=START + timedelta(hours=2),
        config=make_config(),
    )

    assert issues == ["STALE_LIVE_SNAPSHOT"]


def test_future_snapshot():
    snapshot = {
        "forecast_origin": START.isoformat(),
    }

    issues = check_snapshot_time(
        snapshot=snapshot,
        as_of=START - timedelta(seconds=1),
        config=make_config(),
    )

    assert issues == ["FUTURE_SNAPSHOT_ORIGIN"]


def test_empty_persistent_state(
    tmp_path,
):
    state_path = tmp_path / "lifecycle.sqlite3"

    state, exists = read_committed_state(
        state_path=state_path,
        kind="ENVIRONMENTAL",
        source_origin=SOURCE,
    )

    assert not exists

    assert state["active_models"] == {}

    assert not state_path.exists()


def test_active_model_selected():
    state, old, _ = make_lifecycle(
        include_challenger=False,
    )

    plan = make_plan(
        state,
        [old],
    )

    assert len(plan) == 1

    assert plan[0]["role"] == "ACTIVE"

    assert plan[0]["status"] == "READY"

    assert plan[0]["candidate_id"] == old["candidate_id"]


def test_active_and_challenger_selected():
    state, old, new = make_lifecycle()

    plan = make_plan(
        state,
        [old, new],
    )

    assert [row["role"] for row in plan] == [
        "ACTIVE",
        "CHALLENGER",
    ]

    assert all(row["status"] == "READY" for row in plan)

    assert plan[1]["candidate_id"] == new["candidate_id"]


def test_landslide_active_and_challenger():
    state, old, new = make_lifecycle(
        kind="LANDSLIDE",
    )

    plan = make_plan(
        state,
        [old, new],
    )

    assert len(plan) == 2

    assert all(row["slot"]["kind"] == "LANDSLIDE" for row in plan)


def test_unadmitted_model_not_selected():
    state, old, new = make_lifecycle(
        include_challenger=False,
    )

    plan = make_plan(
        state,
        [old, new],
    )

    assert len(plan) == 1

    assert plan[0]["role"] == "ACTIVE"


def test_challenger_can_be_disabled():
    state, old, new = make_lifecycle()

    plan = make_plan(
        state,
        [old, new],
        config=make_config(include_challenger_forecasts=False),
    )

    assert len(plan) == 1


def test_missing_active_model_no_fallback():
    state, _, new = make_lifecycle()

    plan = make_plan(
        state,
        [new],
    )

    assert len(plan) == 1

    assert plan[0]["status"] == "BLOCKED"

    assert plan[0]["reason"] == ("ACTIVE_ARTIFACT_UNAVAILABLE")


def test_incompatible_challenger_not_selected():
    state, old, new = make_lifecycle(
        challenger_contract="2.0.0",
    )

    plan = make_plan(
        state,
        [old, new],
    )

    assert len(plan) == 1


def test_snapshot_before_activation_blocked():
    state, old, new = make_lifecycle()

    plan = make_plan(
        state,
        [old, new],
        origin=START - timedelta(seconds=1),
        as_of=START,
    )

    assert plan[0]["status"] == "BLOCKED"

    assert plan[0]["reason"] == ("SNAPSHOT_PRECEDES_MODEL_ACTIVATION")


def test_challenger_waits_for_fresh_snapshot():
    state, old, new = make_lifecycle()

    plan = make_plan(
        state,
        [old, new],
        origin=START + timedelta(minutes=2),
        as_of=START + timedelta(minutes=6),
    )

    assert plan[0]["status"] == "READY"

    assert plan[1]["status"] == "BLOCKED"

    assert plan[1]["reason"] == ("SNAPSHOT_PRECEDES_COMPARISON_START")


def test_insufficient_remaining_lead():
    state, old, new = make_lifecycle()

    plan = make_plan(
        state,
        [old, new],
        origin=START,
        as_of=START + timedelta(seconds=3570),
    )

    assert plan[0]["status"] == "BLOCKED"

    assert plan[0]["reason"] == ("INSUFFICIENT_FORECAST_LEAD")


def test_completed_challenger_not_repeated():
    state, old, new = make_lifecycle()

    state["events"].append(
        {
            "action": ("CHALLENGER_REVIEW_COMPLETED"),
            "incumbent_id": old["candidate_id"],
            "challenger_id": new["candidate_id"],
        }
    )

    plan = make_plan(
        state,
        [old, new],
    )

    assert len(plan) == 1


def test_dynamic_long_horizon():
    candidate = make_candidate(
        "long-model",
        horizon=31_536_000,
    )

    state = empty_state(
        "ENVIRONMENTAL",
        SOURCE,
    )

    update_lifecycle(
        state=state,
        candidates=[candidate],
        evidence=[],
        policy=ModelLifecyclePolicy(
            policy_version="test",
        ),
        as_of=START,
    )

    plan = make_plan(
        state,
        [candidate],
    )

    assert len(plan) == 1

    assert plan[0]["slot"]["horizon_seconds"] == 31_536_000


def test_plan_does_not_modify_state():
    state, old, new = make_lifecycle()

    original = canonical_sha256(state)

    make_plan(
        state,
        [old, new],
    )

    assert canonical_sha256(state) == original


@pytest.mark.parametrize(
    ("allowed", "expected"),
    [
        (None, ["model-a", "model-b"]),
        ({"model-b"}, ["model-b"]),
        (set(), []),
    ],
)
def test_environmental_model_filter(
    monkeypatch,
    tmp_path,
    allowed,
    expected,
):
    module = operational_ml_inference

    snapshot = {
        "source_origin": SOURCE,
        "forecast_origin": START.isoformat(),
        "snapshot_sha256": "a" * 64,
    }

    manifests = [
        (
            tmp_path / name,
            SimpleNamespace(model_id=name),
        )
        for name in (
            "model-a",
            "model-b",
        )
    ]

    executed = []

    def fake_infer(**kwargs):
        executed.append(kwargs["manifest"].model_id)

        return {
            "status": "AWAITING_LOCAL_MODEL_TRUST",
            "metadata_compatible": True,
            "model_artifact_verified": True,
            "evaluation_evidence_verified": True,
            "model_artifact_loaded": False,
            "prediction_generated": False,
            "prediction": None,
        }

    monkeypatch.setattr(
        module,
        "validate_snapshot",
        lambda snapshot: None,
    )

    monkeypatch.setattr(
        module,
        "discover_manifests",
        lambda root: (
            manifests,
            [],
        ),
    )

    monkeypatch.setattr(
        module,
        "infer_registered_candidate",
        fake_infer,
    )

    module.build_operational_inference_report(
        snapshot=snapshot,
        registry_directory=tmp_path,
        allowed_model_ids=allowed,
    )

    assert executed == expected


def test_landslide_group_filter(
    monkeypatch,
    tmp_path,
):
    module = landslide_live_inference

    now = datetime.now(UTC)

    snapshot = {
        "snapshot_version": ("live-cross-sensor-snapshot-1.0.0"),
        "source_origin": SOURCE,
        "forecast_origin": now.isoformat(),
        "cross_sensor_features_generated": True,
    }

    snapshot["snapshot_sha256"] = canonical_sha256(snapshot)

    groups = []

    artifacts = []

    for name in (
        "group-a",
        "group-b",
    ):
        groups.append(
            {
                "group_id": name,
                "group_contract": {
                    "zone_id": "ZONE-01",
                    "horizon_seconds": 3600,
                },
                "evaluation": {
                    "evaluation_policy_passed": True,
                },
                "calibration": {
                    "fitted": True,
                    "calibration_sha256": ("c" * 64),
                },
                "group_evaluation_sha256": (canonical_sha256({"group": name})),
                "selected_candidate": {
                    "model": name,
                },
            }
        )

        artifacts.append(
            {
                "group_id": name,
            }
        )

    evaluation = {
        "groups": groups,
        "source_origin": SOURCE,
        "evaluation_report_sha256": ("d" * 64),
    }

    verified_group_counts = []

    loaded_groups = []

    def fake_verify(**kwargs):
        verified_group_counts.append(len(kwargs["evaluation_report"]["groups"]))

    def fake_load(**kwargs):
        group_id = kwargs["artifact"]["group_id"]

        loaded_groups.append(group_id)

        return (
            object(),
            {
                "model": group_id,
                "artifact_sha256": ("e" * 64),
                "manifest_sha256": ("f" * 64),
            },
        )

    monkeypatch.setattr(
        module,
        "snapshot_configuration",
        lambda snapshot: {},
    )

    monkeypatch.setattr(
        module,
        "verify_evaluation_report",
        fake_verify,
    )

    monkeypatch.setattr(
        module,
        "assess_temporal_readiness",
        lambda **kwargs: [],
    )

    monkeypatch.setattr(
        module,
        "index_zone_features",
        lambda snapshot: {
            "ZONE-01": {},
        },
    )

    monkeypatch.setattr(
        module,
        "assess_feature_compatibility",
        lambda **kwargs: {
            "compatible": True,
        },
    )

    monkeypatch.setattr(
        module,
        "load_verified_candidate",
        fake_load,
    )

    monkeypatch.setattr(
        module,
        "predict_window_scores",
        lambda **kwargs: (
            0.2,
            0.15,
        ),
    )

    result = module.build_landslide_inference_report(
        snapshot=snapshot,
        dataset={
            "dataset_sha256": "a" * 64,
        },
        split_report={
            "split_report_sha256": "b" * 64,
        },
        training_report={
            "training_report_sha256": ("c" * 64),
            "groups": groups,
            "artifacts": artifacts,
        },
        evaluation_report=evaluation,
        run_directory=tmp_path,
        config=(module.load_landslide_inference_config()),
        as_of=now,
        trust_local_models=True,
        allowed_group_ids={
            "group-b",
        },
    )

    assert verified_group_counts == [2]

    assert loaded_groups == ["group-b"]

    assert result["evaluated_model_count"] == 1

    assert result["available_forecast_count"] == 1


def test_empty_lifecycle_execution(
    monkeypatch,
    tmp_path,
):
    module = lifecycle_inference

    snapshot = {
        "source_origin": SOURCE,
        "forecast_origin": (datetime.now(UTC).isoformat()),
        "snapshot_sha256": "a" * 64,
    }

    monkeypatch.setattr(
        module,
        "validate_snapshot",
        lambda snapshot: None,
    )

    path = tmp_path / "lifecycle.sqlite3"

    result = module.run_lifecycle_inference(
        snapshot=snapshot,
        config=make_config(),
        state_path=path,
        registry_directory=(tmp_path / "registry"),
    )

    assert result["status"] == ("NO_COMMITTED_ACTIVE_MODELS")

    assert result["active_forecast_count"] == 0

    assert result["challenger_forecast_count"] == 0

    assert not path.exists()

    assert not result["production_approval"]

    verify_checksum(
        result,
        "lifecycle_inference_sha256",
    )


def test_recording_requires_explicit_trust(
    monkeypatch,
    tmp_path,
):
    module = lifecycle_inference

    snapshot = {
        "source_origin": SOURCE,
        "forecast_origin": (datetime.now(UTC).isoformat()),
        "snapshot_sha256": "a" * 64,
    }

    monkeypatch.setattr(
        module,
        "validate_snapshot",
        lambda snapshot: None,
    )

    with pytest.raises(
        ValueError,
        match="local model trust",
    ):
        module.run_lifecycle_inference(
            snapshot=snapshot,
            config=make_config(),
            state_path=(tmp_path / "lifecycle.sqlite3"),
            record_development_forecasts=True,
            trust_local_models=False,
        )


def test_native_report_export(
    tmp_path,
):
    native = {
        "status": "DEVELOPMENT",
        "inference_report_sha256": ("a" * 64),
    }

    report = {
        "native_reports": [
            {
                "kind": "ENVIRONMENTAL",
                "role": "ACTIVE",
                "report": native,
            }
        ]
    }

    paths = lifecycle_inference.export_native_reports(
        report=report,
        directory=tmp_path,
    )

    assert len(paths) == 1

    assert paths[0].is_file()

    assert lifecycle_inference.load_json(paths[0]) == native
