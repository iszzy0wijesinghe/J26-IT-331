"""Tests for the GeoNex C3 prospective issuance ledger."""

import sqlite3
from contextlib import closing
from datetime import timedelta

import pytest
from test_c3_operational_champion_selection import (
    ORIGIN,
    make_inference,
    make_prediction,
)

from components.c3_forecasting import (
    operational_forecast_ledger as ledger,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


@pytest.fixture
def ledger_path(tmp_path):
    return tmp_path / "forecast_ledger.sqlite3"


@pytest.fixture
def clock(monkeypatch):
    current = {"now": ORIGIN + timedelta(minutes=5)}

    monkeypatch.setattr(
        ledger,
        "utc_now",
        lambda: current["now"],
    )

    return current


def record(
    ledger_path,
    predictions,
):
    return ledger.record_forecasts(
        inference_report=make_inference(predictions),
        ledger_path=ledger_path,
    )


def make_reconciliation(
    prediction,
    *,
    actual_value=0.50,
):
    parent = make_inference([prediction])

    target = ledger.parse_timestamp(prediction["target_at"])

    error = actual_value - prediction["predicted_value"]

    row = {
        **prediction,
        "status": "RECONCILED_VERIFIED_ACTUAL",
        "actual_value": actual_value,
        "actual_reconciled": True,
        "actual_evidence_verified": True,
        "actual_event_id": "golden-event-001",
        "actual_observation_id": "golden-observation-001",
        "actual_observed_at": target.isoformat(),
        "actual_available_at": (target + timedelta(seconds=5)).isoformat(),
        "actual_stored_at": (target + timedelta(seconds=10)).isoformat(),
        "actual_trust_label": "TRUSTED",
        "actual_credibility_label": "CLEAN",
        "actual_is_estimated": False,
        "c4_assessment_id": "c4-001",
        "c1_assessment_id": "c1-001",
        "c2_recovery_event_id": None,
        "signed_error": error,
        "absolute_error": abs(error),
        "squared_error": error**2,
    }

    report = {
        "reconciliation_version": ("operational-forecast-reconciliation-1.0.0"),
        "source_origin": prediction["source_origin"],
        "snapshot_sha256": prediction["snapshot_sha256"],
        "parent_inference_report_sha256": (parent["inference_report_sha256"]),
        "reconciled_as_of": (target + timedelta(minutes=1)).isoformat(),
        "input_prediction_count": 1,
        "rejected_golden_record_count": 0,
        "rows": [row],
        "production_approval": False,
        "automatic_learning_performed": False,
        "automatic_warning_authorized": False,
    }

    report["reconciliation_sha256"] = canonical_sha256(report)

    return report


def resign_reconciliation(report):
    report.pop("reconciliation_sha256", None)

    report["reconciliation_sha256"] = canonical_sha256(report)

    return report


def test_ledger_initialization(
    ledger_path,
):
    ledger.initialize_ledger(ledger_path)

    assert ledger_path.is_file()


def test_empty_forecast_report(
    ledger_path,
    clock,
):
    report = record(
        ledger_path,
        [],
    )

    assert report["status"] == "NO_FORECASTS_TO_ISSUE"

    assert report["newly_recorded_count"] == 0


def test_prospective_forecast_recorded(
    ledger_path,
    clock,
):
    report = record(
        ledger_path,
        [make_prediction()],
    )

    assert report["newly_recorded_count"] == 1

    assert report["rejected_issuance_count"] == 0


def test_past_target_rejected(
    ledger_path,
    clock,
):
    clock["now"] = ORIGIN + timedelta(hours=2)

    report = record(
        ledger_path,
        [make_prediction(horizon_seconds=3600)],
    )

    assert report["newly_recorded_count"] == 0

    assert report["rejected_issuance_count"] == 1


def test_insufficient_lead_time(
    ledger_path,
    clock,
):
    clock["now"] = ORIGIN + timedelta(
        minutes=59,
        seconds=30,
    )

    report = record(
        ledger_path,
        [make_prediction()],
    )

    assert report["rejected_issuance_count"] == 1


def test_future_origin_rejected(
    ledger_path,
    clock,
):
    clock["now"] = ORIGIN - timedelta(seconds=1)

    with pytest.raises(
        ValueError,
        match="origin is in the future",
    ):
        record(
            ledger_path,
            [make_prediction()],
        )


def test_duplicate_issuance_idempotent(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    first = record(
        ledger_path,
        [prediction],
    )

    second = record(
        ledger_path,
        [prediction],
    )

    assert first["newly_recorded_count"] == 1

    assert second["newly_recorded_count"] == 0

    assert second["already_recorded_count"] == 1


def test_original_issuance_time_preserved(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    first = record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(minutes=30)

    second = record(
        ledger_path,
        [prediction],
    )

    assert first["decisions"][0]["receipt_sha256"] == second["decisions"][0]["receipt_sha256"]


def test_retry_after_maturity_preserves_receipt(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(hours=2)

    report = record(
        ledger_path,
        [prediction],
    )

    assert report["already_recorded_count"] == 1


def test_conflicting_prediction_rejected(
    ledger_path,
    clock,
):
    prediction = make_prediction(
        predicted_value=0.45,
    )

    record(
        ledger_path,
        [prediction],
    )

    modified = {
        **prediction,
        "predicted_value": 0.90,
    }

    report = record(
        ledger_path,
        [modified],
    )

    assert report["rejected_issuance_count"] == 1

    assert report["decisions"][0]["status"] == "ISSUANCE_IDENTITY_CONFLICT"


def test_issuance_update_blocked(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    with closing(sqlite3.connect(ledger_path)) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                UPDATE forecast_issuances
                SET receipt_json = '{}'
                """
            )


def test_issuance_delete_blocked(
    ledger_path,
    clock,
):
    record(
        ledger_path,
        [make_prediction()],
    )

    with closing(sqlite3.connect(ledger_path)) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM forecast_issuances")


def test_parent_report_update_blocked(
    ledger_path,
    clock,
):
    record(
        ledger_path,
        [make_prediction()],
    )

    with closing(sqlite3.connect(ledger_path)) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                UPDATE inference_reports
                SET report_json = '{}'
                """
            )


def test_receipt_integrity(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    with closing(sqlite3.connect(ledger_path)) as connection:
        receipt = ledger.load_stored_receipt(
            connection,
            prediction["prediction_id"],
        )

    ledger.verify_issuance_receipt(receipt)

    assert receipt["prediction"] == prediction

    assert receipt["externally_trusted_timestamp"] is False


def test_dynamic_horizon_issuance(
    ledger_path,
    clock,
):
    predictions = [
        make_prediction(
            model_id=f"model_{index}",
            horizon_seconds=horizon,
        )
        for index, horizon in enumerate([1800, 3600, 86400, 604800, 31536000])
    ]

    report = record(
        ledger_path,
        predictions,
    )

    assert report["newly_recorded_count"] == 5


def test_valid_reconciliation_review(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(hours=2)

    report = ledger.review_reconciliation(
        reconciliation_report=make_reconciliation(prediction),
        ledger_path=ledger_path,
    )

    assert report["eligible_development_calibration_count"] == 1

    assert report["rows"][0]["local_issuance_verified"] is True


def test_missing_issuance_excluded(
    ledger_path,
    clock,
):
    ledger.initialize_ledger(ledger_path)

    clock["now"] = ORIGIN + timedelta(hours=2)

    report = ledger.review_reconciliation(
        reconciliation_report=make_reconciliation(make_prediction()),
        ledger_path=ledger_path,
    )

    assert report["eligible_development_calibration_count"] == 0


def test_estimated_actual_excluded(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(hours=2)

    reconciliation = make_reconciliation(prediction)

    reconciliation["rows"][0]["actual_is_estimated"] = True

    report = ledger.review_reconciliation(
        reconciliation_report=resign_reconciliation(reconciliation),
        ledger_path=ledger_path,
    )

    assert report["eligible_development_calibration_count"] == 0


def test_modified_error_excluded(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(hours=2)

    reconciliation = make_reconciliation(prediction)

    reconciliation["rows"][0]["absolute_error"] = 0.0

    report = ledger.review_reconciliation(
        reconciliation_report=resign_reconciliation(reconciliation),
        ledger_path=ledger_path,
    )

    assert report["eligible_development_calibration_count"] == 0


def test_wrong_actual_timestamp_excluded(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(hours=2)

    reconciliation = make_reconciliation(prediction)

    reconciliation["rows"][0]["actual_observed_at"] = ORIGIN.isoformat()

    report = ledger.review_reconciliation(
        reconciliation_report=resign_reconciliation(reconciliation),
        ledger_path=ledger_path,
    )

    assert report["eligible_development_calibration_count"] == 0


def test_modified_prediction_value_excluded(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    record(
        ledger_path,
        [prediction],
    )

    clock["now"] = ORIGIN + timedelta(hours=2)

    reconciliation = make_reconciliation(prediction)

    reconciliation["rows"][0]["predicted_value"] = 0.90

    report = ledger.review_reconciliation(
        reconciliation_report=resign_reconciliation(reconciliation),
        ledger_path=ledger_path,
    )

    assert report["eligible_development_calibration_count"] == 0


def test_reconciliation_checksum_tampering(
    ledger_path,
    clock,
):
    ledger.initialize_ledger(ledger_path)

    reconciliation = make_reconciliation(make_prediction())

    reconciliation["rows"][0]["actual_value"] = 0.99

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        ledger.review_reconciliation(
            reconciliation_report=reconciliation,
            ledger_path=ledger_path,
        )


def test_no_production_authorization(
    ledger_path,
    clock,
):
    prediction = make_prediction()

    issuance = record(
        ledger_path,
        [prediction],
    )

    assert issuance["production_approval"] is False

    assert issuance["automatic_learning_performed"] is False

    assert issuance["externally_trusted_timestamp"] is False
