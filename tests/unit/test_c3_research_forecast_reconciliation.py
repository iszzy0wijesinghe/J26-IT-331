"""Tests for C3 automatic research forecast reconciliation."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.research_forecast_executor import (
    build_forecast_record,
)
from components.c3_forecasting.research_forecast_reconciliation import (
    reconcile_forecast,
    reconcile_forecast_timeline,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)


class FakeConfig:
    """Configuration identity for reconciliation tests."""

    def model_dump(self, *, mode):
        return {
            "registry_version": "registry-v1",
        }


class FakeRegistry:
    """Controlled measurement metadata."""

    version = "registry-v1"

    config = FakeConfig()

    def get_sensor(
        self,
        zone_id,
        sensor_instance_id,
    ):
        return SimpleNamespace(family="soil_moisture")

    def get_family(self, family):
        return SimpleNamespace(
            canonical_unit="fraction",
            minimum=0.0,
            maximum=1.0,
        )


class FakeReplay:
    """Controlled observations for reconciliation."""

    def __init__(self):
        self.config = SimpleNamespace(
            target_tolerance_seconds=300,
            assumed_availability_delay_seconds=60,
        )

        self.candidates = []

        self.calls = []

    def target_candidates(
        self,
        zone_id,
        sensor_instance_id,
        *,
        start_time,
        end_time,
    ):
        self.calls.append(
            (
                zone_id,
                sensor_instance_id,
                start_time,
                end_time,
            )
        )

        return [item for item in self.candidates if (start_time <= item.observed_at <= end_time)]

    def snapshot(
        self,
        forecast_origin,
        *,
        zone_ids,
    ):
        return SimpleNamespace(
            replay_policy_sha256=("replay-policy-v1"),
        )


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
def target(origin):
    return origin + timedelta(hours=1)


@pytest.fixture
def registry():
    return FakeRegistry()


def make_actual(
    observed_at,
    *,
    value=0.30,
    eligible=True,
    observation_id="actual-001",
):
    return SimpleNamespace(
        observed_at=observed_at,
        assumed_available_at=(observed_at + timedelta(seconds=60)),
        is_eligible=eligible,
        value=value,
        observation=SimpleNamespace(
            observation_id=observation_id,
            registry_version="registry-v1",
        ),
    )


@pytest.fixture
def replay(target):
    engine = FakeReplay()

    engine.candidates = [make_actual(target)]

    return engine


@pytest.fixture
def forecast(origin, target):
    return build_forecast_record(
        zone_id="ZONE-A",
        origin=origin,
        target_at=target,
        horizon_seconds=3600,
        sensor_instance_id="SM-A1",
        family="soil_moisture",
        unit="fraction",
        method="PERSISTENCE",
        model_id="persistence-v1",
        split_sha256="a" * 64,
        status="AVAILABLE",
        predicted_value=0.28,
        input_event_ids=("input-observation-001",),
    )


@pytest.fixture
def arguments(
    forecast,
    replay,
    registry,
    target,
):
    return {
        "forecast": forecast,
        "replay": replay,
        "registry": registry,
        "as_of": (target + timedelta(hours=2)),
        "absolute_tolerance": 0.005,
    }


def rehash_forecast(forecast):
    """Recalculate fixture identity after intentional changes."""

    forecast.pop(
        "forecast_id",
        None,
    )

    forecast["forecast_id"] = "research-forecast:" + fingerprint(forecast)


def test_successful_reconciliation(
    arguments,
):
    result = reconcile_forecast(**arguments)

    assert result["status"] == ("RECONCILED")

    assert result["predicted_value"] == 0.28

    assert result["actual_value"] == 0.30


def test_signed_error(arguments):
    result = reconcile_forecast(**arguments)

    assert result["signed_error"] == (pytest.approx(0.02))


def test_absolute_error(arguments):
    result = reconcile_forecast(**arguments)

    assert result["absolute_error"] == (pytest.approx(0.02))


def test_outside_tolerance(arguments):
    result = reconcile_forecast(**arguments)

    assert result["outcome"] == ("OUTSIDE_TOLERANCE")


def test_within_tolerance(
    arguments,
    replay,
):
    replay.candidates[0].value = 0.282

    result = reconcile_forecast(**arguments)

    assert result["outcome"] == ("WITHIN_TOLERANCE")


def test_exact_match(
    arguments,
    replay,
):
    replay.candidates[0].value = 0.28

    result = reconcile_forecast(**arguments)

    assert result["outcome"] == ("EXACT_MATCH")

    assert result["absolute_error"] == 0.0


def test_overprediction_signed_error(
    arguments,
    replay,
):
    replay.candidates[0].value = 0.25

    result = reconcile_forecast(**arguments)

    assert result["signed_error"] == (pytest.approx(-0.03))


def test_pending_target_window(
    arguments,
    replay,
    target,
):
    arguments["as_of"] = target

    result = reconcile_forecast(**arguments)

    assert result["status"] == "PENDING"

    assert replay.calls == []


def test_pending_assumed_availability_delay(
    arguments,
    target,
):
    arguments["as_of"] = target + timedelta(seconds=300)

    result = reconcile_forecast(**arguments)

    assert result["status"] == "PENDING"


def test_exact_maturity_boundary(
    arguments,
    target,
):
    arguments["as_of"] = target + timedelta(seconds=360)

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("RECONCILED")


def test_missing_actual_observation(
    arguments,
    replay,
):
    replay.candidates = []

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("NO_ELIGIBLE_ACTUAL")

    assert result["actual_value"] is None


def test_ineligible_actual_excluded(
    arguments,
    replay,
):
    replay.candidates[0].is_eligible = False

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("NO_ELIGIBLE_ACTUAL")


def test_late_actual_availability_excluded(
    arguments,
    replay,
):
    replay.candidates[0].assumed_available_at = arguments["as_of"] + timedelta(seconds=1)

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("NO_ELIGIBLE_ACTUAL")


def test_exact_target_alignment(
    arguments,
):
    result = reconcile_forecast(**arguments)

    assert result["alignment_error_seconds"] == (0.0)


def test_nearest_target_alignment(
    arguments,
    replay,
    target,
):
    replay.candidates = [
        make_actual(
            target + timedelta(seconds=120),
            observation_id="actual-120",
        ),
        make_actual(
            target - timedelta(seconds=30),
            observation_id="actual-30",
        ),
    ]

    result = reconcile_forecast(**arguments)

    assert result["actual_observation_id"] == ("actual-30")

    assert result["alignment_error_seconds"] == (-30.0)


def test_ambiguous_target_alignment(
    arguments,
    replay,
    target,
):
    replay.candidates = [
        make_actual(
            target - timedelta(seconds=30),
            observation_id="actual-before",
        ),
        make_actual(
            target + timedelta(seconds=30),
            observation_id="actual-after",
        ),
    ]

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("AMBIGUOUS_ACTUAL")

    assert result["actual_value"] is None


def test_zero_actual_is_valid(
    arguments,
    replay,
):
    replay.candidates[0].value = 0.0

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("RECONCILED")

    assert result["actual_value"] == 0.0


def test_original_forecast_not_modified(
    arguments,
    forecast,
):
    original = deepcopy(forecast)

    reconcile_forecast(**arguments)

    assert forecast == original


def test_forecast_identity_tampering(
    arguments,
    forecast,
):
    forecast["predicted_value"] = 0.99

    with pytest.raises(
        ValueError,
        match="forecast identity mismatch",
    ):
        reconcile_forecast(**arguments)


def test_invalid_forecast_target_timing(
    arguments,
    forecast,
):
    forecast["horizon_seconds"] = 7200

    rehash_forecast(forecast)

    with pytest.raises(
        ValueError,
        match="target timing mismatch",
    ):
        reconcile_forecast(**arguments)


def test_unavailable_forecast(
    arguments,
    forecast,
):
    forecast["status"] = "UNAVAILABLE"

    forecast["predicted_value"] = None

    rehash_forecast(forecast)

    result = reconcile_forecast(**arguments)

    assert result["status"] == ("FORECAST_UNAVAILABLE")


def test_actual_registry_mismatch(
    arguments,
    replay,
):
    replay.candidates[0].observation.registry_version = "different-registry"

    with pytest.raises(
        ValueError,
        match="registry mismatch",
    ):
        reconcile_forecast(**arguments)


@pytest.mark.parametrize(
    "invalid_tolerance",
    [
        -1.0,
        float("nan"),
        float("inf"),
        True,
    ],
)
def test_invalid_comparison_tolerance(
    arguments,
    invalid_tolerance,
):
    arguments["absolute_tolerance"] = invalid_tolerance

    with pytest.raises(
        ValueError,
        match="Absolute tolerance",
    ):
        reconcile_forecast(**arguments)


def test_deterministic_reconciliation_identity(
    arguments,
):
    first = reconcile_forecast(**arguments)

    second = reconcile_forecast(**arguments)

    assert first == second


def test_causal_attribution_not_invented(
    arguments,
):
    result = reconcile_forecast(**arguments)

    assert result["causal_attribution"] == ("NOT_ESTABLISHED")


def test_no_automatic_production_approval(
    arguments,
):
    result = reconcile_forecast(**arguments)

    assert result["production_approval"] is False


@pytest.fixture
def timeline(
    forecast,
    registry,
):
    return {
        "assessment_context": "RETROSPECTIVE",
        "production_approval": False,
        "zone_id": forecast["zone_id"],
        "registry_sha256": configuration_digest(registry.config),
        "replay_policy_sha256": ("replay-policy-v1"),
        "total_forecasts": 1,
        "plan": {
            "split_sha256": (forecast["split_sha256"]),
            "forecast_origin": (forecast["forecast_origin"]),
        },
        "forecasts": [forecast],
    }


@pytest.fixture
def timeline_arguments(
    timeline,
    replay,
    registry,
    target,
):
    return {
        "timeline": timeline,
        "replay": replay,
        "registry": registry,
        "as_of": (target + timedelta(hours=2)),
        "tolerances": {
            (
                "soil_moisture",
                "fraction",
            ): 0.005,
        },
    }


def test_timeline_reconciliation(
    timeline_arguments,
):
    result = reconcile_forecast_timeline(**timeline_arguments)

    assert result["total_forecasts"] == 1

    assert result["reconciled_forecasts"] == 1

    assert result["outside_tolerance"] == 1

    assert result["unique_actual_targets"] == 1


def test_timeline_mae(
    timeline_arguments,
):
    result = reconcile_forecast_timeline(**timeline_arguments)

    assert result["mean_absolute_error"] == (pytest.approx(0.02))


def test_duplicate_original_forecast(
    timeline_arguments,
    timeline,
    forecast,
):
    timeline["forecasts"].append(deepcopy(forecast))

    timeline["total_forecasts"] = 2

    with pytest.raises(
        ValueError,
        match="Duplicate original forecast",
    ):
        reconcile_forecast_timeline(**timeline_arguments)


def test_timeline_accounting_mismatch(
    timeline_arguments,
    timeline,
):
    timeline["total_forecasts"] = 500

    with pytest.raises(
        ValueError,
        match="accounting mismatch",
    ):
        reconcile_forecast_timeline(**timeline_arguments)


def test_missing_family_tolerance(
    timeline_arguments,
):
    timeline_arguments["tolerances"] = {}

    with pytest.raises(
        ValueError,
        match="Missing reconciliation tolerance",
    ):
        reconcile_forecast_timeline(**timeline_arguments)


def test_timeline_registry_mismatch(
    timeline_arguments,
    timeline,
):
    timeline["registry_sha256"] = "different-registry"

    with pytest.raises(
        ValueError,
        match="registry identity mismatch",
    ):
        reconcile_forecast_timeline(**timeline_arguments)


def test_timeline_replay_policy_mismatch(
    timeline_arguments,
    timeline,
):
    timeline["replay_policy_sha256"] = "different-replay-policy"

    with pytest.raises(
        ValueError,
        match="replay policy mismatch",
    ):
        reconcile_forecast_timeline(**timeline_arguments)
