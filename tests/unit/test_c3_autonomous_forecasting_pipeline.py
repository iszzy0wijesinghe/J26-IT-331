"""Tests for the autonomous C3 forecasting cycle."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting import (
    autonomous_forecasting_pipeline as pipeline,
)
from components.c3_forecasting.autonomous_forecasting_pipeline import (
    AutonomousPipelineConfig,
    atomic_write_json,
    build_dashboard_timeline,
    execution_lock,
    load_autonomous_pipeline_config,
    new_run_directory,
    run_autonomous_cycle,
    validate_profile,
    validate_snapshot_relationship,
    validate_threshold_context,
)
from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
    load_json,
    verify_checksum,
    write_report,
)

SOURCE = "PHYSICAL_DEMO"

ORIGIN = datetime(
    2026,
    1,
    1,
    17,
    0,
    tzinfo=UTC,
)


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


def make_config(**changes):
    values = {
        "policy_version": "test-1.0.0",
        "learn_environmental_thresholds": True,
        "stage_timeout_seconds": 60,
        "threshold_policy_path": ("test_threshold_policy.json"),
        "lifecycle_inference_config_path": ("test_lifecycle_config.json"),
        "lifecycle_state_path": ("test_lifecycle.sqlite3"),
        "landslide_ledger_path": ("test_landslide.sqlite3"),
    }

    values.update(changes)

    return AutonomousPipelineConfig.model_validate(values)


def make_profile(tmp_path):
    configuration_root = pipeline.DEFAULT_PROFILE_PATH.parent

    return {
        "environment": "DEVELOPMENT",
        "source_origin": SOURCE,
        "timezone": "Asia/Colombo",
        "configuration_paths": {
            "golden_schema": str(configuration_root / "golden_schema.json"),
            "sensor_registry": str(configuration_root / "sensor_registry.json"),
            "feature_config": str(configuration_root / "feature_config.json"),
            "cross_sensor_config": str(configuration_root / "cross_sensor_config.json"),
            "readiness_config": None,
        },
        "storage_paths": {
            "live_snapshots": str(tmp_path / "snapshots"),
            "operational_models": str(tmp_path / "registry"),
        },
    }


def make_sensor_snapshot(
    origin=ORIGIN,
):
    return seal(
        {
            "snapshot_version": ("live-feature-snapshot-1.0.0"),
            "source_origin": SOURCE,
            "forecast_origin": (origin.isoformat()),
            "status": ("NO_READY_PRIMARY_SENSORS"),
            "registry_sha256": "a" * 64,
            "production_approval": False,
        },
        "snapshot_sha256",
    )


def make_cross_snapshot(
    sensor_snapshot,
):
    return seal(
        {
            "snapshot_version": ("live-cross-sensor-snapshot-1.0.0"),
            "source_origin": SOURCE,
            "forecast_origin": sensor_snapshot["forecast_origin"],
            "parent_snapshot_sha256": (sensor_snapshot["snapshot_sha256"]),
            "cross_sensor_status": ("NO_SENSOR_FEATURE_ROWS"),
            "registry_sha256": (sensor_snapshot["registry_sha256"]),
            "production_approval": False,
        },
        "snapshot_sha256",
    )


def make_threshold_report(
    origin=ORIGIN,
):
    return seal(
        {
            "threshold_version": ("environmental-threshold-learning-1.0.0"),
            "source_origin": SOURCE,
            "status": ("NO_REGISTERED_PRIMARY_SENSORS"),
            "learned_as_of": (origin - timedelta(minutes=1)).isoformat(),
            "registry_sha256": "a" * 64,
            "learned_sensor_count": 0,
            "descriptive_environmental_thresholds_only": True,
            "production_approval": False,
        },
        "threshold_report_sha256",
    )


def make_empty_inference(
    snapshot,
):
    return seal(
        {
            "lifecycle_inference_version": ("lifecycle-inference-1.0.0"),
            "source_origin": SOURCE,
            "status": ("NO_COMMITTED_ACTIVE_MODELS"),
            "forecast_origin": snapshot["forecast_origin"],
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "blockers": [],
            "active_forecast_count": 0,
            "challenger_forecast_count": 0,
            "active_forecasts": [],
            "challenger_forecasts": [],
            "native_reports": [],
            "execution_results": [],
            "production_approval": False,
        },
        "lifecycle_inference_sha256",
    )


def add_forecast(
    inference,
    *,
    kind="ENVIRONMENTAL",
    role="ACTIVE",
    zone="ZONE-01",
    sensor="SM-01",
    horizon=3600,
    identity="model-a",
):
    origin = datetime.fromisoformat(inference["forecast_origin"])

    target = origin + timedelta(seconds=horizon)

    forecast = {
        "source_origin": SOURCE,
        "snapshot_sha256": inference["snapshot_sha256"],
        "zone_id": zone,
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "horizon_seconds": horizon,
        "production_approval": False,
    }

    if kind == "ENVIRONMENTAL":
        forecast.update(
            {
                "sensor_instance_id": sensor,
                "model_id": identity,
                "prediction_status": ("DEVELOPMENT_SENSOR_FORECAST"),
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "predicted_value": 0.32,
            }
        )

        collection = "predictions"

    else:
        sensor = None

        forecast.update(
            {
                "status": ("DEVELOPMENT_SCORE_AVAILABLE"),
                "calibrated_development_score": 0.15,
                "group_id": identity,
            }
        )

        collection = "forecast_windows"

    native = seal(
        {
            "source_origin": SOURCE,
            "snapshot_sha256": inference["snapshot_sha256"],
            "forecast_origin": (origin.isoformat()),
            collection: [forecast],
            "production_approval": False,
        },
        "inference_report_sha256",
    )

    candidate_id = canonical_sha256(
        {
            "identity": identity,
            "kind": kind,
        }
    )

    slot_id = canonical_sha256(
        {
            "kind": kind,
            "zone": zone,
            "sensor": sensor,
            "horizon": horizon,
        }
    )

    native_entry = {
        "kind": kind,
        "role": role,
        "candidate_id": candidate_id,
        "report": native,
    }

    inference["native_reports"].append(native_entry)

    entry = seal(
        {
            "kind": kind,
            "role": role,
            "slot_id": slot_id,
            "candidate_id": candidate_id,
            "parent_inference_report_sha256": (native["inference_report_sha256"]),
            "forecast": forecast,
        },
        "entry_sha256",
    )

    if role == "ACTIVE":
        inference["active_forecasts"].append(entry)

        inference["active_forecast_count"] += 1

    else:
        inference["challenger_forecasts"].append(entry)

        inference["challenger_forecast_count"] += 1

    seal(
        inference,
        "lifecycle_inference_sha256",
    )

    return entry


def make_inference():
    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    return make_empty_inference(cross)


def make_timeline(
    inference,
    *,
    as_of=None,
):
    return build_dashboard_timeline(
        inference_report=inference,
        timezone_name="Asia/Colombo",
        as_of=(as_of or ORIGIN + timedelta(seconds=10)),
    )


def install_fake_modules(
    monkeypatch,
    *,
    fail_module=None,
    mixed_source=False,
):
    """Provide controlled reports for orchestration tests."""

    origin = datetime.now(UTC)

    documents = {}

    called = []

    captured_arguments = {}

    def fake_execute(
        module,
        arguments,
        *,
        log_path,
        timeout_seconds,
    ):
        called.append(module)

        captured_arguments[module] = list(arguments)

        assert timeout_seconds > 0

        log_path.write_text(
            "Test execution\n",
            encoding="utf-8",
        )

        if module == fail_module:
            raise RuntimeError("Simulated execution failure")

        output_index = arguments.index("--output") + 1

        path = arguments[output_index]

        if module == ("environmental_threshold_learning"):
            document = make_threshold_report(origin)

        elif module == "live_snapshot_service":
            document = make_sensor_snapshot(origin)

        elif module == "live_cross_sensor_snapshot":
            document = make_cross_snapshot(documents["live_snapshot_service"])

            if mixed_source:
                document["source_origin"] = "OTHER_SOURCE"

                seal(
                    document,
                    "snapshot_sha256",
                )

        elif module == "lifecycle_inference":
            document = make_empty_inference(documents["live_cross_sensor_snapshot"])

        else:
            raise AssertionError(f"Unexpected module: {module}")

        documents[module] = document

        write_report(
            path,
            document,
        )

    monkeypatch.setattr(
        pipeline,
        "execute_module",
        fake_execute,
    )

    return called, captured_arguments


def test_default_configuration():
    config = load_autonomous_pipeline_config()

    assert config.policy_version == "1.0.0"

    assert config.stage_timeout_seconds == 900

    assert config.learn_environmental_thresholds


@pytest.mark.parametrize(
    "timeout",
    [0, -1, True, 1.5],
)
def test_invalid_timeout(timeout):
    with pytest.raises(ValueError):
        make_config(stage_timeout_seconds=timeout)


def test_valid_profile(tmp_path):
    validate_profile(make_profile(tmp_path))


def test_missing_profile_mapping(tmp_path):
    profile = make_profile(tmp_path)

    profile["configuration_paths"]["sensor_registry"] = None

    with pytest.raises(
        ValueError,
        match="sensor_registry",
    ):
        validate_profile(profile)


def test_external_profile_rejected(
    tmp_path,
):
    profile = make_profile(tmp_path)

    profile["source_origin"] = "EXTERNAL"

    with pytest.raises(ValueError):
        validate_profile(profile)


def test_non_development_profile_rejected(
    tmp_path,
):
    profile = make_profile(tmp_path)

    profile["environment"] = "PRODUCTION"

    with pytest.raises(ValueError):
        validate_profile(profile)


def test_unique_run_directories(
    tmp_path,
):
    first = new_run_directory(
        tmp_path,
        SOURCE,
    )

    second = new_run_directory(
        tmp_path,
        SOURCE,
    )

    assert first != second

    assert first.is_dir()

    assert second.is_dir()


def test_execution_lock_prevents_overlap(
    tmp_path,
):
    path = tmp_path / "execution.sqlite3"

    with execution_lock(path):
        with pytest.raises(
            RuntimeError,
            match="Another autonomous",
        ):
            with execution_lock(path):
                pass

    # Confirm that the lock is reusable.
    with execution_lock(path):
        assert path.exists()


def test_lock_released_after_exception(
    tmp_path,
):
    path = tmp_path / "execution.sqlite3"

    with pytest.raises(RuntimeError):
        with execution_lock(path):
            raise RuntimeError("Simulated interruption")

    with execution_lock(path):
        assert path.exists()


def test_snapshot_parent_relationship():
    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    validate_snapshot_relationship(
        sensor,
        cross,
    )


def test_snapshot_parent_mismatch():
    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    cross["parent_snapshot_sha256"] = "b" * 64

    with pytest.raises(
        ValueError,
        match="parent snapshot",
    ):
        validate_snapshot_relationship(
            sensor,
            cross,
        )


def test_incomplete_database_snapshot_rejected():
    sensor = make_sensor_snapshot()

    sensor["database_snapshot_completed"] = False

    cross = make_cross_snapshot(sensor)

    with pytest.raises(
        ValueError,
        match="did not complete",
    ):
        validate_snapshot_relationship(
            sensor,
            cross,
        )


def test_valid_threshold_context():
    threshold = make_threshold_report()

    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    validate_threshold_context(
        threshold,
        cross,
    )


def test_threshold_registry_mismatch():
    threshold = make_threshold_report()

    threshold["registry_sha256"] = "f" * 64

    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    with pytest.raises(
        ValueError,
        match="registry mismatch",
    ):
        validate_threshold_context(
            threshold,
            cross,
        )


def test_postdated_threshold_rejected():
    threshold = make_threshold_report()

    threshold["learned_as_of"] = (ORIGIN + timedelta(minutes=1)).isoformat()

    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    with pytest.raises(
        ValueError,
        match="postdates",
    ):
        validate_threshold_context(
            threshold,
            cross,
        )


def test_empty_dashboard_timeline():
    result = make_timeline(make_inference())

    assert result["status"] == ("NO_ACTIVE_FORECASTS")

    assert result["available_forecast_count"] == 0

    assert result["days"] == []

    assert result["maximum_available_horizon_seconds"] is None


def test_environmental_timeline_value():
    inference = make_inference()

    add_forecast(
        inference,
        horizon=3600,
    )

    result = make_timeline(inference)

    point = result["days"][0]["forecast_points"][0]

    assert point["predicted_value"] == pytest.approx(0.32)

    assert point["canonical_unit"] == "fraction"

    assert point["kind"] == "ENVIRONMENTAL"


def test_landslide_score_not_daily_probability():
    inference = make_inference()

    add_forecast(
        inference,
        kind="LANDSLIDE",
        horizon=86400,
    )

    result = make_timeline(inference)

    day = result["days"][0]

    point = day["forecast_points"][0]

    assert point["landslide_development_score"] == pytest.approx(0.15)

    assert day["daily_landslide_probability"] is None

    assert not point["field_probability_verified"]


def test_active_and_landslide_combined():
    inference = make_inference()

    add_forecast(
        inference,
        kind="ENVIRONMENTAL",
    )

    add_forecast(
        inference,
        kind="LANDSLIDE",
    )

    result = make_timeline(inference)

    assert result["available_forecast_count"] == 2

    assert result["day_count"] == 1


def test_local_date_grouping():
    inference = make_inference()

    add_forecast(
        inference,
        horizon=3600,
    )

    add_forecast(
        inference,
        horizon=7200,
    )

    result = make_timeline(inference)

    assert [day["local_date"] for day in result["days"]] == [
        "2026-01-01",
        "2026-01-02",
    ]


def test_long_dynamic_horizon():
    inference = make_inference()

    add_forecast(
        inference,
        horizon=31_536_000,
    )

    result = make_timeline(inference)

    assert result["maximum_available_horizon_seconds"] == 31_536_000

    assert not result["continuous_coverage_verified"]

    assert not result["extrapolation_performed"]


def test_challenger_excluded_from_timeline():
    inference = make_inference()

    add_forecast(
        inference,
        role="ACTIVE",
        identity="old-model",
    )

    add_forecast(
        inference,
        role="CHALLENGER",
        identity="new-model",
    )

    result = make_timeline(inference)

    assert result["available_forecast_count"] == 1

    assert not result["challenger_forecasts_included"]


def test_expired_forecast_excluded():
    inference = make_inference()

    add_forecast(
        inference,
        horizon=3600,
    )

    result = make_timeline(
        inference,
        as_of=ORIGIN + timedelta(hours=2),
    )

    assert result["expired_forecast_count"] == 1

    assert result["available_forecast_count"] == 0


def test_duplicate_active_slot_rejected():
    inference = make_inference()

    add_forecast(
        inference,
        identity="model-a",
    )

    add_forecast(
        inference,
        identity="model-b",
    )

    with pytest.raises(
        ValueError,
        match="Multiple active forecasts",
    ):
        make_timeline(inference)


def test_native_report_tampering_rejected():
    inference = make_inference()

    add_forecast(inference)

    inference["native_reports"][0]["report"]["source_origin"] = "CHANGED"

    seal(
        inference,
        "lifecycle_inference_sha256",
    )

    with pytest.raises(
        ValueError,
        match="Invalid checksum",
    ):
        make_timeline(inference)


def test_modified_forecast_not_in_native_report():
    inference = make_inference()

    entry = add_forecast(inference)

    # Separate the active entry from the original
    # native prediction before altering it.
    entry["forecast"] = deepcopy(entry["forecast"])

    entry["forecast"]["predicted_value"] = 0.99

    seal(
        entry,
        "entry_sha256",
    )

    seal(
        inference,
        "lifecycle_inference_sha256",
    )

    with pytest.raises(
        ValueError,
        match="missing from native report",
    ):
        make_timeline(inference)


def test_timeline_integrity():
    inference = make_inference()

    add_forecast(inference)

    result = make_timeline(inference)

    verify_checksum(
        result,
        "timeline_sha256",
    )

    point = result["days"][0]["forecast_points"][0]

    verify_checksum(
        point,
        "timeline_point_sha256",
    )


def test_atomic_reference_replacement(
    tmp_path,
):
    path = tmp_path / "latest.json"

    atomic_write_json(
        path,
        {"run_id": "first"},
    )

    atomic_write_json(
        path,
        {"run_id": "second"},
    )

    assert load_json(path) == {
        "run_id": "second",
    }

    assert list(tmp_path.glob("*.tmp")) == []


def test_complete_empty_cycle(
    monkeypatch,
    tmp_path,
):
    called, _ = install_fake_modules(monkeypatch)

    root = tmp_path / "runs"

    result = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=root,
    )

    assert called == [
        "environmental_threshold_learning",
        "live_snapshot_service",
        "live_cross_sensor_snapshot",
        "lifecycle_inference",
    ]

    assert result["status"] == ("COMPLETED_NO_ACTIVE_FORECASTS")

    assert result["completed_stage_count"] == 4

    assert result["active_forecast_count"] == 0

    assert (root / "latest_physical_demo.json").is_file()

    verify_checksum(
        result,
        "cycle_report_sha256",
    )

    reference = load_json(root / "latest_physical_demo.json")

    verify_checksum(
        reference,
        "reference_sha256",
    )

    assert reference["cycle_report_sha256"] == result["cycle_report_sha256"]


def test_threshold_stage_can_be_disabled(
    monkeypatch,
    tmp_path,
):
    called, _ = install_fake_modules(monkeypatch)

    result = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(learn_environmental_thresholds=False),
        run_root=tmp_path / "runs",
    )

    assert "environmental_threshold_learning" not in called

    assert result["completed_stage_count"] == 3


def test_stage_failure_stops_pipeline(
    monkeypatch,
    tmp_path,
):
    called, _ = install_fake_modules(
        monkeypatch,
        fail_module="live_snapshot_service",
    )

    result = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=tmp_path / "runs",
    )

    assert result["status"] == "FAILED"

    assert result["failed_stage_count"] == 1

    assert "lifecycle_inference" not in called

    assert not result["eligible_for_latest_publication"]


def test_source_mismatch_blocks_publication(
    monkeypatch,
    tmp_path,
):
    install_fake_modules(
        monkeypatch,
        mixed_source=True,
    )

    root = tmp_path / "runs"

    result = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=root,
    )

    assert result["status"] == "FAILED"

    assert not (root / "latest_physical_demo.json").exists()


def test_failed_cycle_preserves_latest_success(
    monkeypatch,
    tmp_path,
):
    root = tmp_path / "runs"

    install_fake_modules(monkeypatch)

    first = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=root,
    )

    latest_path = root / "latest_physical_demo.json"

    previous = load_json(latest_path)

    install_fake_modules(
        monkeypatch,
        fail_module="lifecycle_inference",
    )

    second = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=root,
    )

    assert second["status"] == "FAILED"

    assert first["run_id"] != second["run_id"]

    assert load_json(latest_path) == previous


def test_explicit_trust_required_for_recording(
    tmp_path,
):
    with pytest.raises(
        ValueError,
        match="local model trust",
    ):
        run_autonomous_cycle(
            profile=make_profile(tmp_path),
            config=make_config(),
            run_root=tmp_path / "runs",
            record_development_forecasts=True,
            trust_local_models=False,
        )


def test_recording_arguments_forwarded(
    monkeypatch,
    tmp_path,
):
    _, arguments = install_fake_modules(monkeypatch)

    result = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=tmp_path / "runs",
        trust_local_models=True,
        record_development_forecasts=True,
    )

    values = arguments["lifecycle_inference"]

    assert "--trust-local-models" in values

    assert "--record-development-forecasts" in values

    assert "--environmental-ledger" in values

    assert "--landslide-ledger" in values

    assert result["ledger_recording_requested"]


def test_no_automatic_production_approval(
    monkeypatch,
    tmp_path,
):
    install_fake_modules(monkeypatch)

    result = run_autonomous_cycle(
        profile=make_profile(tmp_path),
        config=make_config(),
        run_root=tmp_path / "runs",
    )

    assert not result["production_approval"]

    assert not result["automatic_warning_authorized"]

    assert not result["adaptive_retraining_performed"]

    assert not result["continuous_scheduler_started"]


def test_existing_persisted_snapshot_without_completion_field():
    """Support the existing persisted snapshot format."""

    sensor = make_sensor_snapshot()

    sensor.pop(
        "database_snapshot_completed",
        None,
    )

    seal(
        sensor,
        "snapshot_sha256",
    )

    cross = make_cross_snapshot(sensor)

    validate_snapshot_relationship(
        sensor,
        cross,
    )


def test_explicit_database_completion_preserved():
    """Accept a snapshot declaring successful completion."""

    sensor = make_sensor_snapshot()

    sensor["database_snapshot_completed"] = True

    seal(
        sensor,
        "snapshot_sha256",
    )

    cross = make_cross_snapshot(sensor)

    validate_snapshot_relationship(
        sensor,
        cross,
    )


def test_invalid_database_completion_value_rejected():
    """Reject a non-boolean completion declaration."""

    sensor = make_sensor_snapshot()

    sensor["database_snapshot_completed"] = "true"

    seal(
        sensor,
        "snapshot_sha256",
    )

    cross = make_cross_snapshot(sensor)

    with pytest.raises(
        ValueError,
        match="did not complete",
    ):
        validate_snapshot_relationship(
            sensor,
            cross,
        )


def test_cross_sensor_registry_mismatch_rejected():
    """Reject cross-sensor features from another registry."""

    sensor = make_sensor_snapshot()

    cross = make_cross_snapshot(sensor)

    cross["registry_sha256"] = "f" * 64

    seal(
        cross,
        "snapshot_sha256",
    )

    with pytest.raises(
        ValueError,
        match="registry mismatch",
    ):
        validate_snapshot_relationship(
            sensor,
            cross,
        )
