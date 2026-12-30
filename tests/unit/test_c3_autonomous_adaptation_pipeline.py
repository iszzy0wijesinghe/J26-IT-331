"""Tests for the autonomous C3 adaptation planner."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting import (
    autonomous_adaptation_pipeline as adaptation,
)
from components.c3_forecasting.autonomous_learning_pipeline import (
    write_json,
)
from components.c3_forecasting.model_lifecycle_manager import (
    verify_checksum,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


@pytest.fixture
def config():

    return adaptation.load_autonomous_adaptation_config()


@pytest.fixture
def cutoff():

    return datetime(
        2026,
        12,
        30,
        12,
        0,
        tzinfo=UTC,
    )


@pytest.fixture
def profile(tmp_path):

    return {
        "environment": "DEVELOPMENT",
        "source_origin": "PHYSICAL_DEMO",
        "configuration_paths": {
            "golden_schema": "golden_schema.json",
            "sensor_registry": "sensor_registry.json",
        },
        "storage_paths": {
            "live_snapshots": str(tmp_path / "live"),
            "operational_datasets": str(tmp_path / "datasets"),
            "candidate_models": str(tmp_path / "candidates"),
            "operational_models": str(tmp_path / "operational"),
        },
    }


def seal(
    document,
    field,
):

    document.pop(
        field,
        None,
    )

    document[field] = canonical_sha256(document)

    return document


def create_pair(
    directory,
    cutoff,
    *,
    kind="ENVIRONMENTAL",
    source_origin="PHYSICAL_DEMO",
    suffix="001",
    create_split=True,
):

    directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    if kind == "ENVIRONMENTAL":
        dataset = {
            "dataset_version": ("operational-dataset-1.0.0"),
            "source_origin": source_origin,
            "configuration": {"label_cutoff": cutoff.isoformat()},
            "production_approval": False,
        }

        dataset_name = f"physical_dataset_{suffix}.json"

        split_name = f"operational_split_{suffix}.json"

        split_version = "operational-dataset-split-1.0.0"

        split_checksum = "split_sha256"

    else:
        dataset = {
            "dataset_version": ("landslide-dataset-builder-1.0.0"),
            "source_origin": source_origin,
            "dataset_as_of": cutoff.isoformat(),
            "production_approval": False,
        }

        dataset_name = f"landslide_candidate_dataset_{suffix}.json"

        split_name = f"landslide_candidate_split_{suffix}.json"

        split_version = "landslide-dataset-splitter-1.0.0"

        split_checksum = "split_report_sha256"

    seal(
        dataset,
        "dataset_sha256",
    )

    dataset_path = directory / dataset_name

    write_json(
        dataset_path,
        dataset,
    )

    split = seal(
        {
            "split_version": split_version,
            "source_origin": source_origin,
            "parent_dataset_sha256": dataset["dataset_sha256"],
            "production_approval": False,
        },
        split_checksum,
    )

    split_path = directory / split_name

    if create_split:
        write_json(
            split_path,
            split,
        )

    return (
        dataset_path,
        split_path,
        dataset,
        split,
    )


def select(
    directory,
    config,
    cutoff,
    kind="ENVIRONMENTAL",
):

    return adaptation.select_dataset_pair(
        kind=kind,
        directory=directory,
        source_origin="PHYSICAL_DEMO",
        config=config,
        as_of=cutoff,
    )


def create_learning_report(
    directory,
):

    started = datetime.now(UTC) - timedelta(seconds=30)

    report = seal(
        {
            "learning_version": ("autonomous-learning-pipeline-1.0.0"),
            "source_origin": "PHYSICAL_DEMO",
            "status": ("COMPLETED_NO_LEARNING_EVIDENCE"),
            "learning_as_of": started.isoformat(),
            "completed_at": started.isoformat(),
            "environmental_learning": {
                "performance_report_path": None,
            },
            "landslide_learning": {
                "performance_report_path": None,
            },
            "production_approval": False,
            "error": None,
        },
        "learning_report_sha256",
    )

    path = directory / "learning_report.json"

    write_json(
        path,
        report,
    )

    return path


def test_default_configuration(config):

    assert config.policy_version == "1.1.0"

    assert config.enable_environmental_adaptation

    assert config.enable_landslide_adaptation


@pytest.mark.parametrize(
    "value",
    [0, -1, True, 1.5],
)
def test_invalid_dataset_age(
    config,
    value,
):

    data = config.model_dump()

    data["maximum_dataset_age_seconds"] = value

    with pytest.raises(ValidationError):
        type(config).model_validate(data)


def test_unknown_adaptation_kind(config):

    with pytest.raises(ValueError):
        adaptation.dataset_contract(
            "UNKNOWN",
            config,
        )


def test_missing_dataset_directory(
    tmp_path,
    config,
    cutoff,
):

    assert (
        select(
            tmp_path / "missing",
            config,
            cutoff,
        )
        is None
    )


def test_environmental_pair_selected(
    tmp_path,
    config,
    cutoff,
):

    _, _, dataset, split = create_pair(
        tmp_path,
        cutoff,
    )

    pair = select(
        tmp_path,
        config,
        cutoff,
    )

    assert pair["dataset_sha256"] == (dataset["dataset_sha256"])

    assert pair["split_sha256"] == (split["split_sha256"])


def test_landslide_pair_selected(
    tmp_path,
    config,
    cutoff,
):

    _, _, dataset, split = create_pair(
        tmp_path,
        cutoff,
        kind="LANDSLIDE",
    )

    pair = select(
        tmp_path,
        config,
        cutoff,
        kind="LANDSLIDE",
    )

    assert pair["dataset_sha256"] == (dataset["dataset_sha256"])

    assert pair["split_sha256"] == (split["split_report_sha256"])


def test_latest_dataset_selected(
    tmp_path,
    config,
    cutoff,
):

    create_pair(
        tmp_path,
        cutoff - timedelta(days=2),
        suffix="001",
    )

    _, _, dataset, _ = create_pair(
        tmp_path,
        cutoff - timedelta(days=1),
        suffix="002",
    )

    pair = select(
        tmp_path,
        config,
        cutoff,
    )

    assert pair["dataset_sha256"] == (dataset["dataset_sha256"])


def test_future_dataset_excluded(
    tmp_path,
    config,
    cutoff,
):

    create_pair(
        tmp_path,
        cutoff + timedelta(days=1),
    )

    assert (
        select(
            tmp_path,
            config,
            cutoff,
        )
        is None
    )


def test_expired_dataset_excluded(
    tmp_path,
    config,
    cutoff,
):

    create_pair(
        tmp_path,
        cutoff - timedelta(days=31),
    )

    assert (
        select(
            tmp_path,
            config,
            cutoff,
        )
        is None
    )


def test_source_separation(
    tmp_path,
    config,
    cutoff,
):

    create_pair(
        tmp_path,
        cutoff,
        source_origin="SIMULATED",
    )

    assert (
        select(
            tmp_path,
            config,
            cutoff,
        )
        is None
    )


def test_incomplete_pair_excluded(
    tmp_path,
    config,
    cutoff,
):

    create_pair(
        tmp_path,
        cutoff,
        create_split=False,
    )

    assert (
        select(
            tmp_path,
            config,
            cutoff,
        )
        is None
    )


def test_incomplete_newer_pair_uses_older_pair(
    tmp_path,
    config,
    cutoff,
):

    _, _, dataset, _ = create_pair(
        tmp_path,
        cutoff - timedelta(days=2),
        suffix="001",
    )

    create_pair(
        tmp_path,
        cutoff - timedelta(days=1),
        suffix="002",
        create_split=False,
    )

    pair = select(
        tmp_path,
        config,
        cutoff,
    )

    assert pair["dataset_sha256"] == (dataset["dataset_sha256"])


def test_dataset_tampering_rejected(
    tmp_path,
    config,
    cutoff,
):

    path, _, dataset, _ = create_pair(
        tmp_path,
        cutoff,
    )

    dataset["configuration"]["label_cutoff"] = (cutoff - timedelta(days=1)).isoformat()

    path.unlink()

    write_json(
        path,
        dataset,
    )

    with pytest.raises(ValueError):
        select(
            tmp_path,
            config,
            cutoff,
        )


def test_ambiguous_splits_rejected(
    tmp_path,
    config,
    cutoff,
):

    _, _, _, split = create_pair(
        tmp_path,
        cutoff,
    )

    split["additional_setting"] = True

    seal(
        split,
        "split_sha256",
    )

    write_json(
        tmp_path / "operational_split_002.json",
        split,
    )

    with pytest.raises(
        ValueError,
        match="Multiple distinct splits",
    ):
        select(
            tmp_path,
            config,
            cutoff,
        )


def test_valid_learning_context(tmp_path):

    path = create_learning_report(tmp_path)

    learning = adaptation.load_learning_context(
        learning_path=path,
        source_origin="PHYSICAL_DEMO",
        as_of=datetime.now(UTC),
    )

    assert learning["error"] is None


def test_learning_source_mismatch(tmp_path):

    path = create_learning_report(tmp_path)

    with pytest.raises(ValueError):
        adaptation.load_learning_context(
            learning_path=path,
            source_origin="SIMULATED",
            as_of=datetime.now(UTC),
        )


def test_empty_adaptation_cycle(
    tmp_path,
    profile,
    config,
):

    path = create_learning_report(tmp_path)

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=path,
        run_root=tmp_path / "runs",
    )

    assert report["status"] == ("COMPLETED_NO_DATASET_PAIRS")

    assert report["completed_kind_count"] == 0

    assert report["error"] is None


def test_adaptation_report_checksum(
    tmp_path,
    profile,
    config,
):

    path = create_learning_report(tmp_path)

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=path,
        run_root=tmp_path / "runs",
    )

    verify_checksum(
        report,
        "adaptation_report_sha256",
    )


def test_no_automatic_production_approval(
    tmp_path,
    profile,
    config,
):

    path = create_learning_report(tmp_path)

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=path,
        run_root=tmp_path / "runs",
    )

    assert report["production_approval"] is False

    assert report["models_trained"] is False

    assert report["model_promotions_performed"] is False


def test_connected_policy_execution(
    tmp_path,
    profile,
    config,
    monkeypatch,
):

    from pathlib import Path

    root = Path(profile["storage_paths"]["operational_datasets"])

    cutoff = datetime.now(UTC) - timedelta(hours=1)

    _, _, dataset, split = create_pair(
        root,
        cutoff,
    )

    learning_path = create_learning_report(tmp_path)

    calls = []

    def fake_run_module(**kwargs):

        module = kwargs["module"]

        calls.append(module)

        if module == "adaptive_retraining_orchestrator":
            return {
                "kind": "ENVIRONMENTAL",
                "dataset_sha256": dataset["dataset_sha256"],
                "split_sha256": split["split_sha256"],
                "status": ("NO_ELIGIBLE_TRAINING_GROUPS"),
                "development_execution_requested": False,
                "models_trained": False,
                "retraining_error": None,
                "eligible_training_group_count": 0,
                "development_example_count": 0,
                "new_development_example_count": 0,
                "performance_review_requested": False,
            }

        return {
            "kind": "ENVIRONMENTAL",
            "status": ("NO_VERIFIED_MODEL_CANDIDATES"),
            "dry_run": True,
            "state_persisted": False,
            "development_model_replaced": False,
            "verified_candidate_count": 0,
            "active_model_count": 0,
        }

    monkeypatch.setattr(
        adaptation,
        "run_module",
        fake_run_module,
    )

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=learning_path,
        run_root=tmp_path / "runs",
    )

    assert report["status"] == ("COMPLETED_ADAPTATION_REVIEW")

    assert report["completed_kind_count"] == 1

    assert calls == [
        "adaptive_retraining_orchestrator",
        "model_lifecycle_manager",
    ]

    assert report["environmental"]["retraining_status"] == "NO_ELIGIBLE_TRAINING_GROUPS"


def test_planning_execution_mode():

    mode = adaptation.validate_execution_options(
        execute_development=False,
        confirm_holdout_history_reviewed=False,
        apply_development=False,
    )

    assert mode == "PLANNING"


def test_development_training_mode():

    mode = adaptation.validate_execution_options(
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=False,
    )

    assert mode == "DEVELOPMENT_TRAINING"


def test_development_adaptation_mode():

    mode = adaptation.validate_execution_options(
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=True,
    )

    assert mode == "DEVELOPMENT_ADAPTATION"


def test_training_without_holdout_review_rejected():

    with pytest.raises(
        ValueError,
        match="holdout usage has been reviewed",
    ):
        adaptation.validate_execution_options(
            execute_development=True,
            confirm_holdout_history_reviewed=False,
            apply_development=False,
        )


def test_lifecycle_without_execution_rejected():

    with pytest.raises(
        ValueError,
        match="require development execution",
    ):
        adaptation.validate_execution_options(
            execute_development=False,
            confirm_holdout_history_reviewed=False,
            apply_development=True,
        )


def test_holdout_confirmation_without_execution_rejected():

    with pytest.raises(ValueError):
        adaptation.validate_execution_options(
            execute_development=False,
            confirm_holdout_history_reviewed=True,
            apply_development=False,
        )


def test_missing_prospective_evidence_not_fabricated(
    tmp_path,
    profile,
):

    learning_path = create_learning_report(tmp_path)

    learning = adaptation.load_learning_context(
        learning_path=learning_path,
        source_origin="PHYSICAL_DEMO",
        as_of=datetime.now(UTC),
    )

    arguments = adaptation.build_lifecycle_evidence_arguments(
        kind="ENVIRONMENTAL",
        profile=profile,
        learning=learning,
        learning_directory=tmp_path,
    )

    assert arguments == []


def test_expired_learning_report_blocks_execution(
    tmp_path,
    profile,
    config,
):

    from components.c3_forecasting.model_lifecycle_manager import (
        load_json,
    )

    path = create_learning_report(tmp_path)

    learning = load_json(path)

    old_time = datetime.now(UTC) - timedelta(hours=2)

    learning["learning_as_of"] = old_time.isoformat()

    learning["completed_at"] = old_time.isoformat()

    seal(
        learning,
        "learning_report_sha256",
    )

    path.unlink()

    write_json(
        path,
        learning,
    )

    with pytest.raises(
        ValueError,
        match="expired",
    ):
        adaptation.run_autonomous_adaptation_cycle(
            profile=profile,
            config=config,
            learning_path=path,
            run_root=tmp_path / "runs",
            execute_development=True,
            confirm_holdout_history_reviewed=True,
        )


def test_old_dataset_blocks_execution(
    tmp_path,
    profile,
    config,
):

    from pathlib import Path

    root = Path(profile["storage_paths"]["operational_datasets"])

    create_pair(
        root,
        datetime.now(UTC) - timedelta(days=2),
    )

    path = create_learning_report(tmp_path)

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=path,
        run_root=tmp_path / "runs",
        execute_development=True,
        confirm_holdout_history_reviewed=True,
    )

    assert report["environmental"]["status"] == ("AWAITING_FRESH_TRAINING_DATASET")

    assert report["models_trained"] is False


@pytest.mark.parametrize(
    "apply_development",
    [False, True],
)
def test_execution_arguments_forwarded(
    tmp_path,
    profile,
    config,
    monkeypatch,
    apply_development,
):

    from pathlib import Path

    root = Path(profile["storage_paths"]["operational_datasets"])

    _, _, dataset, split = create_pair(
        root,
        datetime.now(UTC) - timedelta(hours=1),
    )

    learning_path = create_learning_report(tmp_path)

    calls = {}

    def fake_run_module(**kwargs):

        module = kwargs["module"]

        calls[module] = kwargs["arguments"]

        if module == "adaptive_retraining_orchestrator":
            return {
                "kind": "ENVIRONMENTAL",
                "dataset_sha256": dataset["dataset_sha256"],
                "split_sha256": split["split_sha256"],
                "status": ("NO_ELIGIBLE_TRAINING_GROUPS"),
                "development_execution_requested": True,
                "models_trained": False,
                "retraining_error": None,
                "eligible_training_group_count": 0,
                "development_example_count": 0,
                "new_development_example_count": 0,
                "performance_review_requested": False,
            }

        return {
            "kind": "ENVIRONMENTAL",
            "status": ("NO_VERIFIED_MODEL_CANDIDATES"),
            "dry_run": not apply_development,
            "state_persisted": False,
            "development_model_replaced": False,
            "verified_candidate_count": 0,
            "active_model_count": 0,
        }

    monkeypatch.setattr(
        adaptation,
        "run_module",
        fake_run_module,
    )

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=learning_path,
        run_root=tmp_path / "runs",
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=apply_development,
    )

    assert report["status"] == ("COMPLETED_DEVELOPMENT_ADAPTATION")

    retraining = calls["adaptive_retraining_orchestrator"]

    assert "--execute-development" in retraining

    assert "--confirm-holdout-history-reviewed" in retraining

    lifecycle = calls["model_lifecycle_manager"]

    assert "--dataset" in lifecycle

    assert "--split" in lifecycle

    assert ("--apply-development" in lifecycle) is apply_development


def test_partial_execution_failure_reported(
    tmp_path,
    profile,
    config,
    monkeypatch,
):

    learning_path = create_learning_report(tmp_path)

    def failed_kind(**kwargs):

        raise RuntimeError("Example child execution failure")

    monkeypatch.setattr(
        adaptation,
        "run_adaptation_kind",
        failed_kind,
    )

    report = adaptation.run_autonomous_adaptation_cycle(
        profile=profile,
        config=config,
        learning_path=learning_path,
        run_root=tmp_path / "runs",
        execute_development=True,
        confirm_holdout_history_reviewed=True,
        apply_development=True,
    )

    assert report["status"] == "FAILED"

    assert report["partial_execution_requires_review"] is True

    assert report["models_trained"] is None

    assert report["lifecycle_state_persisted"] is None

    assert report["production_approval"] is False


def test_multiple_reconciliation_reports_forwarded(
    tmp_path,
    profile,
):

    from pathlib import Path

    live = Path(profile["storage_paths"]["live_snapshots"])

    live.mkdir(
        parents=True,
        exist_ok=True,
    )

    ledger = live / "operational_forecast_ledger.sqlite3"

    ledger.touch()

    cutoff = datetime.now(UTC)

    paths = []

    for index in range(2):
        report = seal(
            {
                "source_origin": "PHYSICAL_DEMO",
                "reconciled_as_of": cutoff.isoformat(),
                "sample_identity": index,
            },
            "reconciliation_sha256",
        )

        path = tmp_path / f"reconciliation_{index}.json"

        write_json(
            path,
            report,
        )

        paths.append(str(path))

    learning = {
        "learning_as_of": cutoff.isoformat(),
        "environmental_learning": {
            "reconciliation_reports": paths,
        },
    }

    arguments = adaptation.build_lifecycle_evidence_arguments(
        kind="ENVIRONMENTAL",
        profile=profile,
        learning=learning,
        learning_directory=tmp_path,
    )

    assert arguments.count("--reconciliation-report") == 2

    assert "--forecast-ledger" in arguments

    assert str(ledger.resolve()) in arguments
