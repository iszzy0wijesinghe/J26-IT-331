"""Tests for real numerical research forecast execution."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting.forecast_horizon_planner import (
    CapabilityReport,
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.research_forecast_executor import (
    execute_research_forecasts,
    persistence_model_identity,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)
from shared.enums import SourceOrigin


class FakeConfig:
    """Deterministic configuration for testing."""

    def __init__(self, name):
        self.name = name

        self.enabled_models = ("persistence",)

    def model_dump(self, *, mode):
        return {
            "name": self.name,
            "enabled_models": list(self.enabled_models),
        }


class FakeBaseline:
    """Controlled numerical persistence forecaster."""

    def __init__(self, registry):
        self.registry = registry

        self.config = FakeConfig("baseline-v1")

        self.available = True

        self.calls = []

    def predict(
        self,
        model_name,
        *,
        features,
        family,
        horizon_seconds,
    ):
        self.calls.append(horizon_seconds)

        return SimpleNamespace(
            model_name=model_name,
            family=family,
            canonical_unit="fraction",
            status=("AVAILABLE" if self.available else "STALE_DATA"),
            is_available=self.available,
            predicted_value=(features["latest_value"] if self.available else None),
        )


class FakeReplay:
    """Replay source that rejects future-target access."""

    def __init__(self, snapshot):
        self.value = snapshot

        self.calls = []

    def snapshot(
        self,
        forecast_origin,
        *,
        zone_ids,
    ):
        self.calls.append(
            (
                forecast_origin,
                zone_ids,
            )
        )

        return self.value

    def target_candidates(self, *args, **kwargs):
        raise AssertionError("Forecast execution must not read future targets")


class FakeFeatureEngineer:
    """Controlled point-in-time feature generation."""

    def __init__(
        self,
        registry,
        rows,
    ):
        self.registry = registry

        self.config = FakeConfig("features-v1")

        self.registry_sha256 = configuration_digest(registry.config)

        self.feature_config_sha256 = configuration_digest(self.config)

        self.rows = rows

    def transform(self, snapshot):
        return tuple(self.rows)


@pytest.fixture
def origin():
    return datetime(
        2021,
        12,
        15,
        8,
        tzinfo=UTC,
    )


@pytest.fixture
def registry():
    return SimpleNamespace(
        version="registry-v1",
        config=FakeConfig("registry-v1"),
    )


@pytest.fixture
def baseline(registry):
    return FakeBaseline(registry)


@pytest.fixture
def row(origin):
    return SimpleNamespace(
        zone_id="ZONE-A",
        sensor_instance_id="SM-A1",
        family="soil_moisture",
        canonical_unit="fraction",
        source_origin=SourceOrigin.EXTERNAL,
        forecast_origin=origin,
        feature_version="replay-1.0.0",
        registry_version="registry-v1",
        calibration_version="calibration-v1",
        features={
            "latest_value": 0.32,
            "latest_value_age_seconds": 300,
        },
        input_event_ids=("observation-001",),
    )


@pytest.fixture
def engineer(registry, row):
    return FakeFeatureEngineer(
        registry,
        [row],
    )


@pytest.fixture
def history(origin):
    latest = SimpleNamespace(
        value=0.32,
        observed_at=(origin - timedelta(minutes=5)),
        assumed_available_at=(origin - timedelta(minutes=4)),
        observation=SimpleNamespace(observation_id="observation-001"),
    )

    return SimpleNamespace(latest_eligible_point=latest)


@pytest.fixture
def replay(origin, history):
    snapshot = SimpleNamespace(
        forecast_origin=origin,
        source_origin=SourceOrigin.EXTERNAL,
        assessment_context="RETROSPECTIVE",
        replay_policy_sha256="replay-policy-001",
        get_history=lambda zone, sensor: history,
    )

    return FakeReplay(snapshot)


@pytest.fixture
def report_data(
    baseline,
    engineer,
):
    dataset_version = "research-v1"

    identity = (
        dataset_version
        + ":"
        + fingerprint(
            {
                "dataset_version": dataset_version,
                "replay_policy": "replay-policy-001",
                "feature_config": (engineer.feature_config_sha256),
                "registry": (engineer.registry_sha256),
            }
        )
    )

    model_id = persistence_model_identity(baseline)

    horizons = [
        1800,
        3600,
        10800,
        86400,
    ]

    return {
        "report_version": "1.0.0",
        "assessment_context": "RETROSPECTIVE",
        "split_sha256": "a" * 64,
        "total_sensor_groups": 1,
        "total_groups": len(horizons),
        "qualified_groups": len(horizons),
        "unavailable_groups": 0,
        "sensors": [
            {
                "source_origin": "EXTERNAL",
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-A1",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "dataset_version": identity,
                "feature_version": "replay-1.0.0",
                "registry_version": "registry-v1",
                "calibration_version": ("calibration-v1"),
                "cross_sensor_version": None,
                "evaluated_horizons_seconds": (horizons),
                "qualified_research_horizons_seconds": (horizons),
                "unavailable_horizons_seconds": [],
                "longest_qualified_horizon_seconds": (86400),
                "horizon_results": [
                    {
                        "horizon_seconds": horizon,
                        "status": "RESEARCH_QUALIFIED",
                        "selected_method": "PERSISTENCE",
                        "selected_model_id": model_id,
                        "production_approval": False,
                    }
                    for horizon in horizons
                ],
                "operationally_supported_horizons": [],
                "production_approval": False,
            }
        ],
        "production_approval": False,
    }


@pytest.fixture
def arguments(
    report_data,
    replay,
    engineer,
    baseline,
    origin,
):
    return {
        "report": CapabilityReport.model_validate(report_data),
        "replay": replay,
        "feature_engineer": engineer,
        "baseline": baseline,
        "zone_id": "ZONE-A",
        "required_sensors": ["SM-A1"],
        "forecast_origin": origin,
        "evaluation_label_cutoff": (origin - timedelta(days=1)),
    }


def test_successful_forecast_execution(
    arguments,
):
    result = execute_research_forecasts(**arguments)

    assert result["execution_status"] == ("COMPLETE")

    assert result["total_forecasts"] == 4

    assert result["available_forecasts"] == 4


def test_actual_numerical_predictions(
    arguments,
):
    result = execute_research_forecasts(**arguments)

    assert all(item["predicted_value"] == pytest.approx(0.32) for item in result["forecasts"])


def test_future_timestamps(
    arguments,
    origin,
):
    result = execute_research_forecasts(**arguments)

    expected = (origin + timedelta(days=1)).isoformat()

    assert result["forecasts"][-1]["target_at"] == expected


def test_only_qualified_horizons_executed(
    arguments,
    baseline,
):
    execute_research_forecasts(**arguments)

    assert baseline.calls == [
        1800,
        3600,
        10800,
        86400,
    ]


def test_single_replay_snapshot(
    arguments,
    origin,
    replay,
):
    execute_research_forecasts(**arguments)

    assert replay.calls == [
        (
            origin,
            ["ZONE-A"],
        ),
    ]


def test_evidence_provenance_preserved(
    arguments,
):
    result = execute_research_forecasts(**arguments)

    record = result["forecasts"][0]

    assert record["input_event_ids"] == [
        "observation-001",
    ]

    assert record["latest_observation_id"] == ("observation-001")

    assert len(record["feature_sha256"]) == 64


def test_deterministic_forecast_identity(
    arguments,
):
    first = execute_research_forecasts(**arguments)

    second = execute_research_forecasts(**arguments)

    assert first == second


def test_distinct_forecast_id_per_horizon(
    arguments,
):
    result = execute_research_forecasts(**arguments)

    identities = {item["forecast_id"] for item in result["forecasts"]}

    assert len(identities) == 4


def test_missing_feature_rows(
    arguments,
    engineer,
):
    engineer.rows = []

    result = execute_research_forecasts(**arguments)

    assert result["available_forecasts"] == 0

    assert result["unavailable_forecasts"] == 4


def test_no_eligible_history(
    arguments,
    history,
):
    history.latest_eligible_point = None

    result = execute_research_forecasts(**arguments)

    assert result["forecasts"][0]["reason"] == ("no_eligible_history")


def test_stale_prediction_unavailable(
    arguments,
    baseline,
):
    baseline.available = False

    result = execute_research_forecasts(**arguments)

    assert result["execution_status"] == ("UNAVAILABLE")

    assert result["forecasts"][0]["predicted_value"] is None


def test_zero_measurement_preserved(
    arguments,
    row,
    history,
):
    row.features["latest_value"] = 0.0

    history.latest_eligible_point.value = 0.0

    result = execute_research_forecasts(**arguments)

    assert result["available_forecasts"] == 4

    assert result["forecasts"][0]["predicted_value"] == 0.0


def test_future_observation_rejected(
    arguments,
    origin,
    history,
):
    history.latest_eligible_point.observed_at = origin + timedelta(seconds=1)

    with pytest.raises(
        ValueError,
        match="Future observation",
    ):
        execute_research_forecasts(**arguments)


def test_future_availability_rejected(
    arguments,
    origin,
    history,
):
    history.latest_eligible_point.assumed_available_at = origin + timedelta(seconds=1)

    with pytest.raises(
        ValueError,
        match="Future observation",
    ):
        execute_research_forecasts(**arguments)


def test_model_configuration_change_rejected(
    arguments,
    baseline,
):
    baseline.config.name = "changed-baseline"

    with pytest.raises(
        ValueError,
        match="model identity mismatch",
    ):
        execute_research_forecasts(**arguments)


def test_feature_configuration_change_rejected(
    arguments,
    engineer,
):
    engineer.config.name = "changed-features"

    with pytest.raises(
        ValueError,
        match="Feature configuration changed",
    ):
        execute_research_forecasts(**arguments)


def test_replay_policy_change_rejected(
    arguments,
    replay,
):
    replay.value.replay_policy_sha256 = "changed-policy"

    with pytest.raises(
        ValueError,
        match="replay or feature configuration mismatch",
    ):
        execute_research_forecasts(**arguments)


def test_feature_origin_mismatch(
    arguments,
    row,
):
    row.forecast_origin += timedelta(minutes=10)

    with pytest.raises(
        ValueError,
        match="Feature origin mismatch",
    ):
        execute_research_forecasts(**arguments)


def test_calibration_mismatch(
    arguments,
    row,
):
    row.calibration_version = "different-calibration"

    with pytest.raises(
        ValueError,
        match="feature compatibility mismatch",
    ):
        execute_research_forecasts(**arguments)


def test_missing_latest_provenance(
    arguments,
    row,
):
    row.input_event_ids = ()

    with pytest.raises(
        ValueError,
        match="provenance missing",
    ):
        execute_research_forecasts(**arguments)


def test_latest_feature_mismatch(
    arguments,
    row,
):
    row.features["latest_value"] = 0.50

    with pytest.raises(
        ValueError,
        match="Latest feature value mismatch",
    ):
        execute_research_forecasts(**arguments)


def test_unsupported_resolution_no_forecasts(
    arguments,
    replay,
):
    result = execute_research_forecasts(
        **arguments,
        requested_step_seconds=60,
    )

    assert result["execution_status"] == ("UNAVAILABLE")

    assert result["forecasts"] == []

    assert replay.calls == []


def test_requested_month_remains_partial_plan(
    arguments,
):
    result = execute_research_forecasts(
        **arguments,
        requested_duration_seconds=2592000,
    )

    assert result["plan"]["status"] == "PARTIAL"

    assert result["execution_status"] == ("COMPLETE")

    assert result["plan"]["planned_duration_seconds"] == 86400


def test_qualification_cannot_use_later_labels(
    arguments,
    origin,
):
    arguments["evaluation_label_cutoff"] = origin + timedelta(days=1)

    with pytest.raises(
        ValueError,
        match="precedes evaluation label cutoff",
    ):
        execute_research_forecasts(**arguments)


def test_ml_artifact_missing_no_fallback(
    arguments,
    report_data,
):
    for item in report_data["sensors"][0]["horizon_results"]:
        item["selected_method"] = "ML"

        item["selected_model_id"] = "research-ml-model-v1"

    arguments["report"] = CapabilityReport.model_validate(report_data)

    result = execute_research_forecasts(**arguments)

    assert result["available_forecasts"] == 0

    assert result["forecasts"][0]["reason"] == ("selected_model_artifact_unavailable")


def test_no_operational_approval(
    arguments,
):
    result = execute_research_forecasts(**arguments)

    assert result["production_approval"] is False

    assert all(record["production_approval"] is False for record in result["forecasts"])


def test_json_serializable_forecasts(
    arguments,
):
    result = execute_research_forecasts(**arguments)

    encoded = json.dumps(
        result,
        allow_nan=False,
    )

    decoded = json.loads(encoded)

    assert decoded["total_forecasts"] == 4
