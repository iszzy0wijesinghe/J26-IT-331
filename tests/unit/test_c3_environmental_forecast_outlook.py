"""Tests for date-wise environmental forecast comparisons."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_c3_environmental_threshold_learning import (
    build_report as build_threshold_report,
)
from test_c3_operational_champion_selection import (
    make_inference,
    make_prediction,
)

from components.c3_forecasting.environmental_forecast_outlook import (
    build_environmental_outlook,
    compare_threshold,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

ORIGIN = datetime(
    2026,
    12,
    21,
    10,
    0,
    tzinfo=UTC,
)


def seal(
    document,
    checksum_field,
):
    document.pop(
        checksum_field,
        None,
    )

    document[checksum_field] = canonical_sha256(document)

    return document


def make_documents():
    threshold = build_threshold_report()

    snapshot = seal(
        {
            "source_origin": "PHYSICAL_DEMO",
            "forecast_origin": ORIGIN.isoformat(),
            "registry_sha256": threshold["registry_sha256"],
        },
        "snapshot_sha256",
    )

    prediction = make_prediction()

    prediction["snapshot_sha256"] = snapshot["snapshot_sha256"]

    prediction["prediction_id"] = canonical_sha256(
        {
            field: prediction[field]
            for field in (
                "snapshot_sha256",
                "model_id",
                "model_artifact_sha256",
                "source_origin",
                "zone_id",
                "sensor_instance_id",
                "forecast_origin",
                "horizon_seconds",
                "target_at",
            )
        }
    )

    projection = make_inference([prediction])

    projection["snapshot_sha256"] = snapshot["snapshot_sha256"]

    seal(
        projection,
        "inference_report_sha256",
    )

    identity = {
        field: prediction[field]
        for field in (
            "zone_id",
            "sensor_instance_id",
            "family",
            "canonical_unit",
            "calibration_version",
        )
    }

    origin = prediction["forecast_origin"]

    parent_inference = projection["inference_report_sha256"]

    champion = seal(
        {
            "source_origin": "PHYSICAL_DEMO",
            "forecast_origin": origin,
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "parent_inference_report_sha256": (parent_inference),
            "selected_champion_count": 1,
            "champion_projection": projection,
        },
        "champion_selection_sha256",
    )

    predicted_value = prediction["predicted_value"]

    interval = {
        **identity,
        "source_origin": "PHYSICAL_DEMO",
        "prediction_id": prediction["prediction_id"],
        "model_id": prediction["model_id"],
        "target_at": prediction["target_at"],
        "horizon_seconds": prediction["horizon_seconds"],
        "predicted_value": predicted_value,
        "lower_bound": predicted_value - 0.05,
        "upper_bound": predicted_value + 0.05,
        "nominal_coverage": 0.90,
        "interval_calibrated": True,
    }

    uncertainty = seal(
        {
            "source_origin": "PHYSICAL_DEMO",
            "forecast_origin": origin,
            "calibration_cutoff": origin,
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "parent_inference_report_sha256": (parent_inference),
            "prediction_intervals": [interval],
        },
        "uncertainty_report_sha256",
    )

    capability = seal(
        {
            "source_origin": "PHYSICAL_DEMO",
            "forecast_origin": origin,
            "assessed_as_of": origin,
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "parent_inference_report_sha256": (parent_inference),
            "parent_champion_selection_sha256": (champion["champion_selection_sha256"]),
            "parent_uncertainty_report_sha256": (uncertainty["uncertainty_report_sha256"]),
            "capability_policy": {
                "maximum_forecast_age_seconds": (3600),
            },
            "sensors": [
                {
                    **identity,
                    "horizon_assessments": [
                        {
                            "prediction_id": (prediction["prediction_id"]),
                            "model_id": (prediction["model_id"]),
                            "target_at": (prediction["target_at"]),
                            "horizon_seconds": (prediction["horizon_seconds"]),
                            "development_evidence_supported": (True),
                            "currently_available": (True),
                        }
                    ],
                }
            ],
        },
        "capability_report_sha256",
    )

    return {
        "champion_report": champion,
        "capability_report": capability,
        "uncertainty_report": uncertainty,
        "threshold_report": threshold,
        "snapshot": snapshot,
        "as_of": ORIGIN,
    }


def refresh_uncertainty(
    documents,
):
    uncertainty = documents["uncertainty_report"]

    capability = documents["capability_report"]

    seal(
        uncertainty,
        "uncertainty_report_sha256",
    )

    capability["parent_uncertainty_report_sha256"] = uncertainty["uncertainty_report_sha256"]

    seal(
        capability,
        "capability_report_sha256",
    )


def first_row(
    report,
):
    return report["daily_timeline"][0]["forecast_points"][0]


def test_point_above_threshold():
    result = compare_threshold(
        predicted_value=0.50,
        lower_bound=0.45,
        upper_bound=0.55,
        threshold_value=0.40,
    )

    assert result["point_relation"] == "ABOVE"

    assert result["interval_relation"] == ("ENTIRE_INTERVAL_ABOVE")


def test_point_below_threshold():
    result = compare_threshold(
        predicted_value=0.20,
        lower_bound=0.15,
        upper_bound=0.25,
        threshold_value=0.40,
    )

    assert result["point_relation"] == "BELOW"

    assert result["interval_relation"] == ("ENTIRE_INTERVAL_BELOW")


def test_equal_threshold():
    result = compare_threshold(
        predicted_value=0.40,
        lower_bound=0.35,
        upper_bound=0.45,
        threshold_value=0.40,
    )

    assert result["point_relation"] == "EQUAL"

    assert result["interval_relation"] == ("INTERVAL_OVERLAPS_THRESHOLD")


def test_interval_overlaps_threshold():
    result = compare_threshold(
        predicted_value=0.45,
        lower_bound=0.35,
        upper_bound=0.55,
        threshold_value=0.40,
    )

    assert result["point_relation"] == "ABOVE"

    assert result["interval_relation"] == ("INTERVAL_OVERLAPS_THRESHOLD")


def test_invalid_forecast_interval():
    with pytest.raises(ValueError):
        compare_threshold(
            predicted_value=0.50,
            lower_bound=0.10,
            upper_bound=0.30,
            threshold_value=0.40,
        )


def test_zero_threshold():
    result = compare_threshold(
        predicted_value=0.0,
        lower_bound=0.0,
        upper_bound=0.0,
        threshold_value=0.0,
    )

    assert result["point_relation"] == "EQUAL"

    assert result["interval_relation"] == ("INTERVAL_EQUALS_THRESHOLD")


def test_environmental_outlook_available():
    report = build_environmental_outlook(**make_documents())

    assert report["status"] == ("ENVIRONMENTAL_OUTLOOK_AVAILABLE")

    assert report["available_comparison_count"] == 1

    assert len(first_row(report)["threshold_comparisons"]) == 5


def test_local_date_and_timezone():
    report = build_environmental_outlook(**make_documents())

    row = first_row(report)

    assert row["local_date"] == "2026-12-21"

    assert row["target_local"].endswith("+05:30")


def test_dynamic_supported_horizon():
    documents = make_documents()

    prediction = documents["champion_report"]["champion_projection"]["predictions"][0]

    report = build_environmental_outlook(**documents)

    assert report["available_horizons_seconds"] == [prediction["horizon_seconds"]]

    assert report["maximum_available_horizon_seconds"] == prediction["horizon_seconds"]


def test_unsupported_capability():
    documents = make_documents()

    capability = documents["capability_report"]

    capability["sensors"][0]["horizon_assessments"][0]["currently_available"] = False

    seal(
        capability,
        "capability_report_sha256",
    )

    report = build_environmental_outlook(**documents)

    assert report["available_comparison_count"] == 0

    assert "FORECAST_CAPABILITY_NOT_SUPPORTED" in (first_row(report)["unavailability_reasons"])


def test_missing_thresholds():
    documents = make_documents()

    threshold = documents["threshold_report"]

    threshold["sensors"] = []

    seal(
        threshold,
        "threshold_report_sha256",
    )

    report = build_environmental_outlook(**documents)

    assert "ENVIRONMENTAL_THRESHOLDS_UNAVAILABLE" in (first_row(report)["unavailability_reasons"])


def test_missing_uncertainty_interval():
    documents = make_documents()

    documents["uncertainty_report"]["prediction_intervals"] = []

    refresh_uncertainty(documents)

    report = build_environmental_outlook(**documents)

    assert "CALIBRATED_INTERVAL_UNAVAILABLE" in (first_row(report)["unavailability_reasons"])


def test_post_forecast_threshold_evidence():
    documents = make_documents()

    documents["as_of"] = ORIGIN + timedelta(minutes=5)

    threshold = documents["threshold_report"]

    threshold["learned_as_of"] = (ORIGIN + timedelta(minutes=1)).isoformat()

    seal(
        threshold,
        "threshold_report_sha256",
    )

    report = build_environmental_outlook(**documents)

    assert "THRESHOLD_EVIDENCE_POSTDATES_FORECAST" in (first_row(report)["unavailability_reasons"])


def test_registry_mismatch_rejected():
    documents = make_documents()

    threshold = documents["threshold_report"]

    threshold["registry_sha256"] = "f" * 64

    seal(
        threshold,
        "threshold_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="registry",
    ):
        build_environmental_outlook(**documents)


def test_source_mismatch_rejected():
    documents = make_documents()

    threshold = documents["threshold_report"]

    threshold["source_origin"] = "SIMULATED"

    seal(
        threshold,
        "threshold_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="source",
    ):
        build_environmental_outlook(**documents)


def test_matured_forecast_unavailable():
    documents = make_documents()

    documents["as_of"] = ORIGIN + timedelta(days=1)

    report = build_environmental_outlook(**documents)

    assert "FORECAST_TARGET_ALREADY_MATURED" in (first_row(report)["unavailability_reasons"])

    assert report["available_comparison_count"] == 0


def test_parent_tampering_rejected():
    documents = make_documents()

    documents["threshold_report"]["policy"]["minimum_samples"] = 1

    with pytest.raises(ValueError):
        build_environmental_outlook(**documents)


def test_report_integrity():
    report = build_environmental_outlook(**make_documents())

    copy = deepcopy(report)

    checksum = copy.pop("outlook_report_sha256")

    assert checksum == canonical_sha256(copy)


def test_deterministic_outlook():
    documents = make_documents()

    first = build_environmental_outlook(**documents)

    second = build_environmental_outlook(**deepcopy(documents))

    assert first == second


def test_no_landslide_risk_authorization():
    report = build_environmental_outlook(**make_documents())

    row = first_row(report)

    assert row["landslide_probability"] is None

    assert row["landslide_risk_level"] is None

    assert report["landslide_predictions_generated"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
