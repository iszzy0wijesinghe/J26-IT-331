"""Tests for GeoNex C3 operational forecast reconciliation."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_c3_operational_champion_selection import (
    make_inference,
    make_prediction,
)

from components.c3_forecasting import (
    operational_forecast_reconciliation as reconciliation,
)
from components.c3_forecasting.golden_reader import (
    GoldenReadResult,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums import SourceOrigin

AS_OF = datetime(
    2026,
    12,
    21,
    15,
    0,
    tzinfo=UTC,
)


@pytest.fixture
def registry():
    """Create a real test sensor registry."""

    configuration = load_sensor_registry().model_dump()

    configuration["sensors"] = [
        {
            "zone_id": "ZONE-01",
            "sensor_instance_id": "SM-01",
            "device_id": "DEVICE-01",
            "family": "soil_moisture",
            "input_unit": "fraction",
            "enabled": True,
            "calibration_version": "1.0.0",
            "calibration_scale": 1.0,
            "calibration_offset": 0.0,
            "measurement_state": "calibrated",
            "interval_seconds": 3600,
            "backup_for_sensor_id": None,
        }
    ]

    return SensorRegistry(SensorRegistryConfig.model_validate(configuration))


def make_actual(
    prediction,
    *,
    value=0.50,
    eligible=True,
    estimated=False,
    recovery_id=None,
    event_id="golden-event-001",
    source_origin="PHYSICAL_DEMO",
    device_id="DEVICE-01",
    observed_at=None,
    available_at=None,
    stored_at=None,
):
    """Construct controlled Golden reader evidence."""

    target_at = datetime.fromisoformat(prediction["target_at"])

    observed_at = observed_at or target_at

    available_at = available_at or (observed_at + timedelta(seconds=5))

    stored_at = stored_at or (available_at + timedelta(seconds=5))

    observation = SimpleNamespace(
        golden_observation_id=f"observation-{event_id}",
        zone_id=prediction["zone_id"],
        sensor_instance_id=prediction["sensor_instance_id"],
        device_id=device_id,
        observed_at=observed_at,
        available_at=available_at,
        value=value,
        unit="fraction",
        trust_label=SimpleNamespace(value="TRUSTED"),
        credibility_label=SimpleNamespace(value="CLEAN"),
        recovery_provenance=SimpleNamespace(value="DIRECT"),
        quality_score=1.0,
        is_estimated=estimated,
        c4_assessment_id="c4-assessment-001",
        c1_assessment_id="c1-assessment-001",
        c2_recovery_event_id=recovery_id,
    )

    def is_available_as_of(cutoff):
        return observed_at <= cutoff and available_at <= cutoff and stored_at <= cutoff

    return SimpleNamespace(
        event_id=event_id,
        source_origin=SourceOrigin(source_origin),
        observation=observation,
        stored_at=stored_at,
        is_eligible=eligible,
        is_available_as_of=is_available_as_of,
    )


class ControlledGoldenReader:
    """Provide deterministic Golden reader responses."""

    def __init__(
        self,
        records,
        rejected_records=None,
    ):
        self.records = records

        self.rejected_records = rejected_records or []

        self.calls = []

    def read(self, **kwargs):
        self.calls.append(kwargs)

        return GoldenReadResult(
            records=self.records,
            rejected_records=self.rejected_records,
        )


def make_snapshot(
    inference,
    registry,
):
    """Construct a controlled snapshot identity."""

    return {
        "snapshot_sha256": inference["snapshot_sha256"],
        "source_origin": inference["source_origin"],
        "forecast_origin": inference["forecast_origin"],
        "registry_sha256": configuration_digest(registry.config),
    }


def execute_reconciliation(
    monkeypatch,
    registry,
    predictions,
    records=None,
    *,
    as_of=AS_OF,
):
    """Run reconciliation with controlled database responses."""

    inference = make_inference(predictions)

    snapshot = make_snapshot(
        inference,
        registry,
    )

    monkeypatch.setattr(
        reconciliation,
        "validate_snapshot",
        lambda value: None,
    )

    reader = ControlledGoldenReader(records or [])

    report = reconciliation.build_operational_reconciliation(
        inference_report=inference,
        snapshot=snapshot,
        registry=registry,
        reader=reader,
        as_of=as_of,
    )

    return report, reader


def test_empty_inference(
    monkeypatch,
    registry,
):
    report, reader = execute_reconciliation(
        monkeypatch,
        registry,
        [],
    )

    assert report["status"] == "NO_FORECASTS_TO_RECONCILE"

    assert report["reconciled_prediction_count"] == 0

    assert not reader.calls


def test_pending_prediction(
    monkeypatch,
    registry,
):
    prediction = make_prediction(
        horizon_seconds=86400,
    )

    report, reader = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
    )

    assert report["pending_prediction_count"] == 1

    assert report["rows"][0]["actual_value"] is None

    assert not reader.calls


def test_exact_actual_reconciliation(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    actual = make_actual(prediction)

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [actual],
    )

    assert report["reconciled_prediction_count"] == 1

    assert report["rows"][0]["actual_value"] == 0.50

    assert report["rows"][0]["actual_reconciled"] is True


def test_signed_error(
    monkeypatch,
    registry,
):
    prediction = make_prediction(
        predicted_value=0.60,
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, value=0.50)],
    )

    assert report["rows"][0]["signed_error"] == pytest.approx(-0.10)


def test_absolute_error(
    monkeypatch,
    registry,
):
    prediction = make_prediction(
        predicted_value=0.60,
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, value=0.50)],
    )

    assert report["rows"][0]["absolute_error"] == pytest.approx(0.10)


def test_squared_error(
    monkeypatch,
    registry,
):
    prediction = make_prediction(
        predicted_value=0.40,
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, value=0.50)],
    )

    assert report["rows"][0]["squared_error"] == pytest.approx(0.01)


def test_zero_actual_preserved(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, value=0.0)],
    )

    assert report["rows"][0]["actual_value"] == 0.0

    assert report["rows"][0]["actual_reconciled"] is True


def test_missing_actual(
    monkeypatch,
    registry,
):
    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [make_prediction()],
    )

    assert report["missing_actual_count"] == 1

    assert report["rows"][0]["absolute_error"] is None


def test_nearby_timestamp_not_matched(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    nearby = datetime.fromisoformat(prediction["target_at"]) + timedelta(seconds=1)

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [
            make_actual(
                prediction,
                observed_at=nearby,
            )
        ],
    )

    assert report["missing_actual_count"] == 1


def test_ineligible_actual(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, eligible=False)],
    )

    assert report["ineligible_actual_count"] == 1

    assert report["reconciled_prediction_count"] == 0


def test_estimated_actual_excluded(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, estimated=True)],
    )

    assert report["ineligible_actual_count"] == 1


def test_recovered_actual_excluded(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [
            make_actual(
                prediction,
                recovery_id="c2-recovery-001",
            )
        ],
    )

    assert report["ineligible_actual_count"] == 1


def test_ambiguous_actual(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    first = make_actual(
        prediction,
        event_id="event-first",
        value=0.45,
    )

    second = make_actual(
        prediction,
        event_id="event-second",
        value=0.55,
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [first, second],
    )

    assert report["ambiguous_actual_count"] == 1

    assert report["rows"][0]["actual_value"] is None


def test_duplicate_event_not_double_counted(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    actual = make_actual(prediction)

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [actual, actual],
    )

    assert report["reconciled_prediction_count"] == 1


def test_future_availability_excluded(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    actual = make_actual(
        prediction,
        available_at=AS_OF + timedelta(hours=1),
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [actual],
    )

    assert report["missing_actual_count"] == 1


def test_future_persistence_excluded(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    actual = make_actual(
        prediction,
        stored_at=AS_OF + timedelta(hours=1),
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [actual],
    )

    assert report["missing_actual_count"] == 1


def test_wrong_device_rejected(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [
            make_actual(
                prediction,
                device_id="OTHER-DEVICE",
            )
        ],
    )

    assert report["sensor_contract_mismatch_count"] == 1


def test_original_prediction_preserved(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    original = deepcopy(prediction)

    execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction)],
    )

    assert prediction == original


def test_actual_provenance_preserved(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction)],
    )

    row = report["rows"][0]

    assert row["c4_assessment_id"] == "c4-assessment-001"

    assert row["c1_assessment_id"] == "c1-assessment-001"

    assert row["actual_event_id"] == "golden-event-001"


def test_error_summary(
    monkeypatch,
    registry,
):
    prediction = make_prediction(
        predicted_value=0.40,
    )

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction, value=0.50)],
    )

    group = report["error_summaries"][0]

    assert group["mae"] == pytest.approx(0.10)

    assert group["rmse"] == pytest.approx(0.10)

    assert group["reconciliation_coverage"] == 1.0


def test_multiple_models_separated(
    monkeypatch,
    registry,
):
    first = make_prediction("model_a")

    second = make_prediction(
        "model_b",
        predicted_value=0.55,
    )

    actual = make_actual(first)

    report, reader = execute_reconciliation(
        monkeypatch,
        registry,
        [first, second],
        [actual],
    )

    assert report["reconciled_prediction_count"] == 2

    assert len(report["error_summaries"]) == 2

    assert len(reader.calls) == 1


def test_registry_change_rejected(
    monkeypatch,
    registry,
):
    inference = make_inference([])

    snapshot = make_snapshot(
        inference,
        registry,
    )

    snapshot["registry_sha256"] = "0" * 64

    monkeypatch.setattr(
        reconciliation,
        "validate_snapshot",
        lambda value: None,
    )

    with pytest.raises(
        ValueError,
        match="registry differs",
    ):
        reconciliation.build_operational_reconciliation(
            inference_report=inference,
            snapshot=snapshot,
            registry=registry,
            reader=None,
            as_of=AS_OF,
        )


def test_report_integrity(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction)],
    )

    payload = deepcopy(report)

    checksum = payload.pop("reconciliation_sha256")

    assert canonical_sha256(payload) == checksum


def test_no_unauthorized_learning(
    monkeypatch,
    registry,
):
    prediction = make_prediction()

    report, _ = execute_reconciliation(
        monkeypatch,
        registry,
        [prediction],
        [make_actual(prediction)],
    )

    assert report["automatic_learning_performed"] is False

    assert report["production_approval"] is False

    assert report["rows"][0]["eligible_for_automatic_learning"] is False

    assert report["rows"][0]["eligible_for_uncertainty_calibration"] is False
