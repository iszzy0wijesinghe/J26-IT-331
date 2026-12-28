"""Tests for the unified C3 forecasting timeline."""

from copy import deepcopy
from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_c3_environmental_forecast_outlook import (
    make_documents,
    seal,
)

from components.c3_forecasting.environmental_forecast_outlook import (
    build_environmental_outlook,
)
from components.c3_forecasting.landslide_live_inference import (
    INFERENCE_VERSION,
    make_forecast_window,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.unified_forecast_timeline import (
    UnifiedForecastTimelineConfig,
    build_unified_forecast_timeline,
    load_unified_timeline_config,
    validate_horizon,
    validate_score,
    write_timeline_report,
)


def make_environmental_report():
    """Build the existing environmental outlook report."""

    return build_environmental_outlook(**make_documents())


def first_environmental_row(
    report,
):
    """Return the first environmental source row."""

    return report["daily_timeline"][0]["forecast_points"][0]


def make_landslide_window(
    environmental_report,
    *,
    horizon_seconds=None,
    zone_id=None,
    available=True,
):
    """Create a controlled landslide source report fixture."""

    row = first_environmental_row(environmental_report)

    origin = parse_timestamp(environmental_report["forecast_origin"])

    horizon = row["horizon_seconds"] if horizon_seconds is None else horizon_seconds

    zone = row["zone_id"] if zone_id is None else zone_id

    window = make_forecast_window(
        zone_id=zone,
        horizon_seconds=horizon,
        origin=origin,
        timezone="Asia/Colombo",
    )

    window.update(
        {
            "status": ("DEVELOPMENT_SCORE_AVAILABLE" if available else "UNSUPPORTED_HORIZON"),
            "raw_development_score": (0.65 if available else None),
            "calibrated_development_score": (0.60 if available else None),
            "group_id": ("test-group" if available else None),
            "model": ("logistic_regression" if available else None),
            "artifact_sha256": ("a" * 64 if available else None),
            "manifest_sha256": ("b" * 64 if available else None),
            "calibration_sha256": ("c" * 64 if available else None),
            "group_evaluation_sha256": ("d" * 64 if available else None),
            "feature_compatibility": None,
            "reasons": ([] if available else ["NO_EVALUATED_MODEL_FOR_ZONE_HORIZON"]),
            "snapshot_sha256": (environmental_report["snapshot_sha256"]),
            "source_origin": (environmental_report["source_origin"]),
            "parent_evaluation_report_sha256": ("e" * 64),
            "field_probability_verified": False,
            "automatic_warning_authorized": False,
            "production_approval": False,
        }
    )

    return seal(
        window,
        "forecast_window_sha256",
    )


def make_landslide_report(
    environmental_report,
    windows,
):
    """Create a sealed landslide report for boundary testing."""

    available = [window for window in windows if window["status"] == "DEVELOPMENT_SCORE_AVAILABLE"]

    horizons = sorted({window["horizon_seconds"] for window in available})

    zones = sorted({window["zone_id"] for window in windows})

    report = {
        "inference_version": INFERENCE_VERSION,
        "status": (
            "DEVELOPMENT_LANDSLIDE_SCORES_AVAILABLE"
            if available
            else "NO_COMPATIBLE_LANDSLIDE_FORECASTS"
        ),
        "source_origin": (environmental_report["source_origin"]),
        "forecast_origin": (environmental_report["forecast_origin"]),
        "inference_as_of": (environmental_report["outlook_as_of"]),
        "timezone": "Asia/Colombo",
        "snapshot_sha256": (environmental_report["snapshot_sha256"]),
        "dataset_sha256": "1" * 64,
        "split_report_sha256": "2" * 64,
        "parent_training_report_sha256": "3" * 64,
        "parent_evaluation_report_sha256": "e" * 64,
        "forecast_window_count": len(windows),
        "available_forecast_count": len(available),
        "unavailable_forecast_count": (len(windows) - len(available)),
        "available_horizons_seconds": horizons,
        "maximum_available_horizon_seconds": max(
            horizons,
            default=None,
        ),
        "zone_count": len(zones),
        "zones": [
            {
                "zone_id": zone,
            }
            for zone in zones
        ],
        "forecast_windows": windows,
        "dynamic_horizon_enabled": True,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "continuous_coverage_verified": False,
        "development_scores_generated": bool(available),
        "field_probability_verified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    return seal(
        report,
        "inference_report_sha256",
    )


def empty_environmental_report(
    report,
):
    """Preserve parent identity while removing forecast rows."""

    result = deepcopy(report)

    result.update(
        {
            "status": "NO_CHAMPION_FORECASTS",
            "input_forecast_count": 0,
            "available_comparison_count": 0,
            "unavailable_comparison_count": 0,
            "zone_count": 0,
            "daily_group_count": 0,
            "daily_timeline": [],
            "available_horizons_seconds": [],
            "maximum_available_horizon_seconds": None,
            "environmental_outlook_generated": False,
        }
    )

    return seal(
        result,
        "outlook_report_sha256",
    )


def make_reports():
    """Build two reports sharing one forecast identity."""

    environmental = make_environmental_report()

    landslide = make_landslide_report(
        environmental,
        [make_landslide_window(environmental)],
    )

    return (
        environmental,
        landslide,
    )


def execute_timeline(
    environmental,
    landslide,
    *,
    config=None,
    as_of=None,
):
    """Call the timeline with a deterministic forecast cutoff."""

    cutoff = parse_timestamp(environmental["outlook_as_of"]) if as_of is None else as_of

    return build_unified_forecast_timeline(
        environmental_report=environmental,
        landslide_report=landslide,
        as_of=cutoff,
        config=config,
    )


def all_points(
    report,
):
    """Flatten the generated date-wise point groups."""

    return [point for day in report["daily_timeline"] for point in day["forecast_points"]]


def first_point(
    report,
):
    """Return the first combined timeline point."""

    return all_points(report)[0]


def test_default_configuration():
    config = load_unified_timeline_config()

    assert config.policy_version == "1.0.0"

    assert config.timezone == "Asia/Colombo"

    assert config.maximum_forecast_age_seconds == 3600


def test_invalid_timezone():
    with pytest.raises(ValidationError):
        UnifiedForecastTimelineConfig(timezone="Invalid/Timezone")


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_horizon(value):
    with pytest.raises(ValueError):
        validate_horizon(value)


@pytest.mark.parametrize(
    "value",
    [
        -0.1,
        1.1,
        float("nan"),
        float("inf"),
        True,
    ],
)
def test_invalid_score(value):
    with pytest.raises(ValueError):
        validate_score(
            value,
            "score",
        )


def test_zero_score_is_valid():
    assert (
        validate_score(
            0.0,
            "score",
        )
        == 0.0
    )


def test_combined_timeline():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["status"] == ("BOTH_FORECAST_STREAMS_AVAILABLE")

    assert report["forecast_point_count"] == 1

    assert report["environmental_available_count"] == 1

    assert report["landslide_available_count"] == 1

    assert first_point(report)["status"] == ("BOTH_AVAILABLE")


def test_environmental_value_preserved():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    source = first_environmental_row(environmental)

    entry = first_point(report)["environmental_forecasts"][0]

    assert entry["display_predicted_value"] == (source["predicted_value"])

    assert entry["display_available"] is True


def test_uncertainty_preserved():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    source = first_environmental_row(environmental)

    entry = first_point(report)["environmental_forecasts"][0]

    assert entry["display_lower_bound"] == (source["lower_bound"])

    assert entry["display_upper_bound"] == (source["upper_bound"])

    assert entry["nominal_interval_coverage"] == (source["nominal_interval_coverage"])


def test_threshold_comparisons_preserved():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    source = first_environmental_row(environmental)

    entry = first_point(report)["environmental_forecasts"][0]

    assert entry["threshold_comparisons"] == (source["threshold_comparisons"])


def test_landslide_score_preserved():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    entry = first_point(report)["landslide_forecast"]

    assert entry["display_raw_development_score"] == 0.65

    assert entry["display_calibrated_development_score"] == 0.60

    assert entry["landslide_probability"] is None


def test_zero_landslide_score_preserved():
    environmental, _ = make_reports()

    window = make_landslide_window(environmental)

    window["raw_development_score"] = 0.0

    window["calibrated_development_score"] = 0.0

    seal(
        window,
        "forecast_window_sha256",
    )

    landslide = make_landslide_report(
        environmental,
        [window],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    entry = first_point(report)["landslide_forecast"]

    assert entry["display_available"] is True

    assert entry["display_calibrated_development_score"] == 0.0


def test_environmental_only():
    environmental = make_environmental_report()

    landslide = make_landslide_report(
        environmental,
        [],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["status"] == ("ENVIRONMENTAL_ONLY_AVAILABLE")

    assert first_point(report)["landslide_forecast"] is None

    assert report["maximum_landslide_horizon_seconds"] is None


def test_landslide_only():
    environmental, landslide = make_reports()

    environmental = empty_environmental_report(environmental)

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["status"] == ("LANDSLIDE_ONLY_AVAILABLE")

    assert report["environmental_available_count"] == 0

    assert report["landslide_available_count"] == 1


def test_empty_timeline():
    environmental = empty_environmental_report(make_environmental_report())

    landslide = make_landslide_report(
        environmental,
        [],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["status"] == "NO_FORECAST_POINTS"

    assert report["daily_timeline"] == []

    assert report["available_horizons_seconds"] == []

    assert report["maximum_available_horizon_seconds"] is None


def test_unavailable_landslide_window():
    environmental = make_environmental_report()

    landslide = make_landslide_report(
        environmental,
        [
            make_landslide_window(
                environmental,
                available=False,
            )
        ],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    entry = first_point(report)["landslide_forecast"]

    assert entry["display_available"] is False

    assert entry["display_calibrated_development_score"] is None

    assert report["landslide_available_count"] == 0

    assert report["landslide_unavailable_count"] == 1


def test_unavailable_environmental_comparison():
    documents = make_documents()

    documents["threshold_report"]["sensors"] = []

    seal(
        documents["threshold_report"],
        "threshold_report_sha256",
    )

    environmental = build_environmental_outlook(**documents)

    landslide = make_landslide_report(
        environmental,
        [],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    entry = first_point(report)["environmental_forecasts"][0]

    assert entry["display_available"] is False

    assert entry["display_predicted_value"] is None

    assert "ENVIRONMENTAL_THRESHOLDS_UNAVAILABLE" in entry["unavailability_reasons"]


def test_source_mismatch():
    environmental, landslide = make_reports()

    landslide["source_origin"] = "SIMULATED"

    seal(
        landslide,
        "inference_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="source_origin",
    ):
        execute_timeline(
            environmental,
            landslide,
        )


def test_snapshot_mismatch():
    environmental, landslide = make_reports()

    landslide["snapshot_sha256"] = "f" * 64

    seal(
        landslide,
        "inference_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="snapshot_sha256",
    ):
        execute_timeline(
            environmental,
            landslide,
        )


def test_forecast_origin_mismatch():
    environmental, landslide = make_reports()

    origin = parse_timestamp(landslide["forecast_origin"])

    landslide["forecast_origin"] = (origin + timedelta(seconds=1)).isoformat()

    seal(
        landslide,
        "inference_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="origin",
    ):
        execute_timeline(
            environmental,
            landslide,
        )


def test_environmental_report_tampering():
    environmental, landslide = make_reports()

    environmental["status"] = "MODIFIED"

    with pytest.raises(ValueError):
        execute_timeline(
            environmental,
            landslide,
        )


def test_landslide_report_tampering():
    environmental, landslide = make_reports()

    landslide["status"] = "MODIFIED"

    with pytest.raises(ValueError):
        execute_timeline(
            environmental,
            landslide,
        )


def test_nested_environmental_row_tampering():
    environmental, landslide = make_reports()

    row = first_environmental_row(environmental)

    row["predicted_value"] = 999

    seal(
        environmental,
        "outlook_report_sha256",
    )

    with pytest.raises(ValueError):
        execute_timeline(
            environmental,
            landslide,
        )


def test_nested_landslide_window_tampering():
    environmental, landslide = make_reports()

    landslide["forecast_windows"][0]["calibrated_development_score"] = 0.99

    seal(
        landslide,
        "inference_report_sha256",
    )

    with pytest.raises(ValueError):
        execute_timeline(
            environmental,
            landslide,
        )


def test_duplicate_environmental_prediction():
    environmental, landslide = make_reports()

    group = environmental["daily_timeline"][0]

    group["forecast_points"].append(deepcopy(group["forecast_points"][0]))

    group["forecast_point_count"] = 2

    seal(
        environmental,
        "outlook_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="Duplicate environmental prediction",
    ):
        execute_timeline(
            environmental,
            landslide,
        )


def test_duplicate_landslide_window():
    environmental = make_environmental_report()

    window = make_landslide_window(environmental)

    landslide = make_landslide_report(
        environmental,
        [
            window,
            deepcopy(window),
        ],
    )

    with pytest.raises(
        ValueError,
        match="Duplicate landslide",
    ):
        execute_timeline(
            environmental,
            landslide,
        )


def test_incorrect_target_horizon():
    environmental, landslide = make_reports()

    window = landslide["forecast_windows"][0]

    window["horizon_seconds"] += 1

    seal(
        window,
        "forecast_window_sha256",
    )

    seal(
        landslide,
        "inference_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="target does not match horizon",
    ):
        execute_timeline(
            environmental,
            landslide,
        )


def test_future_parent_evidence():
    environmental, landslide = make_reports()

    as_of = parse_timestamp(environmental["outlook_as_of"])

    landslide["inference_as_of"] = (as_of + timedelta(seconds=1)).isoformat()

    seal(
        landslide,
        "inference_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="Future parent report",
    ):
        execute_timeline(
            environmental,
            landslide,
            as_of=as_of,
        )


def test_naive_datetime_rejected():
    environmental, landslide = make_reports()

    as_of = parse_timestamp(environmental["outlook_as_of"]).replace(tzinfo=None)

    with pytest.raises(
        ValueError,
        match="Timezone-aware",
    ):
        execute_timeline(
            environmental,
            landslide,
            as_of=as_of,
        )


def test_stale_forecasts():
    environmental, landslide = make_reports()

    origin = parse_timestamp(environmental["forecast_origin"])

    config = UnifiedForecastTimelineConfig(maximum_forecast_age_seconds=1)

    report = execute_timeline(
        environmental,
        landslide,
        as_of=origin + timedelta(seconds=2),
        config=config,
    )

    assert report["environmental_available_count"] == 0

    assert report["landslide_available_count"] == 0

    point = first_point(report)

    assert "STALE_FORECAST_ORIGIN" in (point["landslide_forecast"]["unavailability_reasons"])


def test_expired_forecasts():
    environmental, landslide = make_reports()

    target = parse_timestamp(landslide["forecast_windows"][0]["target_at"])

    report = execute_timeline(
        environmental,
        landslide,
        as_of=target,
    )

    assert report["available_horizons_seconds"] == []

    assert report["status"] == ("NO_CURRENT_FORECASTS_AVAILABLE")

    point = first_point(report)

    assert (
        "FORECAST_TARGET_ALREADY_REACHED" in point["landslide_forecast"]["unavailability_reasons"]
    )


def test_dynamic_longer_horizon():
    environmental = make_environmental_report()

    long_horizon = 365 * 86400

    landslide = make_landslide_report(
        environmental,
        [
            make_landslide_window(
                environmental,
                horizon_seconds=long_horizon,
            )
        ],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["maximum_landslide_horizon_seconds"] == long_horizon

    assert report["maximum_available_horizon_seconds"] == long_horizon

    assert report["forecast_point_count"] == 2

    assert report["interpolation_performed"] is False

    assert report["extrapolation_performed"] is False


def test_unsupported_longer_horizon():
    environmental = make_environmental_report()

    long_horizon = 365 * 86400

    landslide = make_landslide_report(
        environmental,
        [
            make_landslide_window(
                environmental,
                horizon_seconds=long_horizon,
                available=False,
            )
        ],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert long_horizon not in report["available_horizons_seconds"]

    assert report["maximum_landslide_horizon_seconds"] is None


def test_zone_separation():
    environmental = make_environmental_report()

    landslide = make_landslide_report(
        environmental,
        [
            make_landslide_window(
                environmental,
                zone_id="DIFFERENT-ZONE",
            )
        ],
    )

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["zone_count"] == 2

    assert report["forecast_point_count"] == 2

    assert report["shared_available_horizons_seconds"] == []

    assert all(point["status"] != "BOTH_AVAILABLE" for point in all_points(report))


def test_local_date_grouping():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    point = first_point(report)

    assert point["local_target_at"].endswith("+05:30")

    assert point["local_date"] == (report["daily_timeline"][0]["local_date"])


def test_configurable_timezone():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
        config=UnifiedForecastTimelineConfig(timezone="UTC"),
    )

    assert report["timezone"] == "UTC"

    assert first_point(report)["local_target_at"].endswith("+00:00")


def test_parent_provenance_preserved():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["parent_environmental_outlook_sha256"] == environmental["outlook_report_sha256"]

    assert report["parent_landslide_inference_sha256"] == landslide["inference_report_sha256"]


def test_original_inputs_unchanged():
    environmental, landslide = make_reports()

    before_environmental = deepcopy(environmental)

    before_landslide = deepcopy(landslide)

    execute_timeline(
        environmental,
        landslide,
    )

    assert environmental == before_environmental

    assert landslide == before_landslide


def test_deterministic_timeline():
    environmental, landslide = make_reports()

    first = execute_timeline(
        environmental,
        landslide,
    )

    second = execute_timeline(
        deepcopy(environmental),
        deepcopy(landslide),
    )

    assert first == second


def test_report_checksum():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    copy = deepcopy(report)

    expected = copy.pop("timeline_report_sha256")

    assert canonical_sha256(copy) == expected


def test_timeline_point_checksum():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    point = deepcopy(first_point(report))

    expected = point.pop("timeline_point_sha256")

    assert canonical_sha256(point) == expected


def test_no_daily_landslide_probability():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    day = report["daily_timeline"][0]

    assert day["daily_landslide_probability"] is None

    assert day["landslide_scores_grouped_by"] == ("WINDOW_END_LOCAL_DATE")

    assert report["daily_landslide_probability_generated"] is False


def test_no_production_authorization():
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    assert report["production_approval"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["risk_classification_authorized"] is False

    assert report["field_probability_verified"] is False


def test_report_file_creation(tmp_path):
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    output = tmp_path / "timeline.json"

    saved = write_timeline_report(
        report=report,
        path=output,
    )

    assert saved == output

    assert output.is_file()


def test_existing_report_not_overwritten(tmp_path):
    environmental, landslide = make_reports()

    report = execute_timeline(
        environmental,
        landslide,
    )

    output = tmp_path / "timeline.json"

    write_timeline_report(
        report=report,
        path=output,
    )

    with pytest.raises(FileExistsError):
        write_timeline_report(
            report=report,
            path=output,
        )
