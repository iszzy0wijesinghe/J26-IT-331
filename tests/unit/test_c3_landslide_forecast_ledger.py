"""Tests for persistent C3 landslide forecast recording."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import timedelta

import pytest
from test_c3_environmental_forecast_outlook import (
    seal,
)
from test_c3_unified_forecast_timeline import (
    make_environmental_report,
    make_landslide_report,
    make_landslide_window,
    make_reports,
)

from components.c3_forecasting.landslide_forecast_ledger import (
    calculate_forecast_id,
    load_ledger_forecasts,
    record_inference_report,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def make_report():
    """Return a controlled valid landslide inference report."""

    _, landslide = make_reports()

    return landslide


def recording_time(
    report,
    seconds=1,
):
    """Return a deterministic recording time."""

    return parse_timestamp(report["inference_as_of"]) + timedelta(seconds=seconds)


def record(
    path,
    report,
    *,
    recorded_at=None,
):
    """Record a test inference document."""

    return record_inference_report(
        ledger_path=path,
        report=report,
        recorded_at=(recording_time(report) if recorded_at is None else recorded_at),
    )


def test_ledger_creation(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    assert path.is_file()

    assert summary["inserted_report_count"] == 1

    assert summary["inserted_forecast_count"] == 1


def test_empty_inference_report(tmp_path):
    environmental = make_environmental_report()

    report = make_landslide_report(
        environmental,
        [],
    )

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    assert summary["status"] == ("NO_AVAILABLE_FORECASTS_TO_RECORD")

    assert summary["total_report_count"] == 1

    assert summary["total_forecast_count"] == 0

    assert (
        load_ledger_forecasts(
            ledger_path=path,
        )
        == []
    )


def test_valid_forecast_recorded(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    assert summary["status"] == "FORECASTS_RECORDED"

    assert summary["input_window_count"] == 1

    assert summary["available_window_count"] == 1

    assert summary["inserted_forecast_count"] == 1

    assert summary["total_link_count"] == 1


def test_forecast_identity_preserved(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecasts = load_ledger_forecasts(
        ledger_path=path,
    )

    window = report["forecast_windows"][0]

    assert forecasts[0]["forecast_id"] == (calculate_forecast_id(window))

    assert forecasts[0]["forecast_window_sha256"] == (window["forecast_window_sha256"])


def test_original_scores_preserved(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    original = report["forecast_windows"][0]

    stored = forecast["forecast_window"]

    assert stored["raw_development_score"] == (original["raw_development_score"])

    assert stored["calibrated_development_score"] == (original["calibrated_development_score"])


def test_model_provenance_preserved(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    original = report["forecast_windows"][0]

    stored = forecast["forecast_window"]

    for field in (
        "model",
        "group_id",
        "artifact_sha256",
        "manifest_sha256",
        "calibration_sha256",
        "group_evaluation_sha256",
        "snapshot_sha256",
    ):
        assert stored[field] == original[field]


def test_duplicate_report_not_counted(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    summary = record(
        path,
        report,
        recorded_at=recording_time(
            report,
            seconds=2,
        ),
    )

    assert summary["status"] == "NO_NEW_FORECASTS"

    assert summary["inserted_report_count"] == 0

    assert summary["inserted_forecast_count"] == 0

    assert summary["existing_forecast_count"] == 1

    assert summary["total_report_count"] == 1

    assert summary["total_forecast_count"] == 1


def test_new_report_same_forecast(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    second_report = deepcopy(report)

    second_report["inference_as_of"] = (recording_time(report)).isoformat()

    seal(
        second_report,
        "inference_report_sha256",
    )

    summary = record(
        path,
        second_report,
    )

    assert summary["inserted_report_count"] == 1

    assert summary["inserted_forecast_count"] == 0

    assert summary["existing_forecast_count"] == 1

    assert summary["inserted_link_count"] == 1

    assert summary["total_report_count"] == 2

    assert summary["total_forecast_count"] == 1

    assert summary["total_link_count"] == 2


def test_first_recording_time_preserved(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    first_time = recording_time(
        report,
        seconds=1,
    )

    record(
        path,
        report,
        recorded_at=first_time,
    )

    record(
        path,
        report,
        recorded_at=recording_time(
            report,
            seconds=10,
        ),
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    assert forecast["first_recorded_at"] == (first_time.isoformat())


def test_backdated_retry_rejected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
        recorded_at=recording_time(
            report,
            seconds=10,
        ),
    )

    with pytest.raises(
        ValueError,
        match="backdate",
    ):
        record(
            path,
            report,
            recorded_at=recording_time(
                report,
                seconds=1,
            ),
        )


def test_unavailable_forecast_not_recorded(tmp_path):
    environmental = make_environmental_report()

    window = make_landslide_window(
        environmental,
        available=False,
    )

    report = make_landslide_report(
        environmental,
        [window],
    )

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    assert summary["input_window_count"] == 1

    assert summary["available_window_count"] == 0

    assert summary["unavailable_window_count"] == 1

    assert summary["total_report_count"] == 1

    assert summary["total_forecast_count"] == 0


def test_zero_score_preserved(tmp_path):
    report = make_report()

    window = report["forecast_windows"][0]

    window["raw_development_score"] = 0.0

    window["calibrated_development_score"] = 0.0

    seal(
        window,
        "forecast_window_sha256",
    )

    seal(
        report,
        "inference_report_sha256",
    )

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]["forecast_window"]

    assert forecast["raw_development_score"] == 0.0

    assert forecast["calibrated_development_score"] == 0.0


def test_conflicting_forecast_rejected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    modified = deepcopy(report)

    window = modified["forecast_windows"][0]

    window["calibrated_development_score"] = 0.99

    seal(
        window,
        "forecast_window_sha256",
    )

    seal(
        modified,
        "inference_report_sha256",
    )

    with pytest.raises(
        ValueError,
        match="Conflicting immutable",
    ):
        record(
            path,
            modified,
        )

    stored = load_ledger_forecasts(
        ledger_path=path,
    )[0]["forecast_window"]

    assert (
        stored["calibrated_development_score"]
        == (report["forecast_windows"][0]["calibrated_development_score"])
    )


def test_transaction_rollback(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    modified = deepcopy(report)

    window = modified["forecast_windows"][0]

    window["raw_development_score"] = 0.90

    seal(
        window,
        "forecast_window_sha256",
    )

    seal(
        modified,
        "inference_report_sha256",
    )

    with pytest.raises(ValueError):
        record(
            path,
            modified,
        )

    with closing(sqlite3.connect(path)) as connection:
        report_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM inference_reports
            """
        ).fetchone()[0]

        forecast_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM landslide_forecasts
            """
        ).fetchone()[0]

    assert report_count == 1

    assert forecast_count == 1


def test_modified_report_checksum_rejected(tmp_path):
    report = make_report()

    report["status"] = "MODIFIED"

    path = tmp_path / "forecasts.sqlite3"

    with pytest.raises(ValueError):
        record(
            path,
            report,
        )

    assert not path.exists()


def test_modified_forecast_checksum_rejected(tmp_path):
    report = make_report()

    report["forecast_windows"][0]["calibrated_development_score"] = 0.99

    seal(
        report,
        "inference_report_sha256",
    )

    path = tmp_path / "forecasts.sqlite3"

    with pytest.raises(ValueError):
        record(
            path,
            report,
        )


def test_source_filtering(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    matching = load_ledger_forecasts(
        ledger_path=path,
        source_origin=report["source_origin"],
    )

    unmatched = load_ledger_forecasts(
        ledger_path=path,
        source_origin="OTHER-SOURCE",
    )

    assert len(matching) == 1

    assert unmatched == []


def test_dynamic_longer_horizon(tmp_path):
    environmental = make_environmental_report()

    long_horizon = 365 * 86400

    window = make_landslide_window(
        environmental,
        horizon_seconds=long_horizon,
    )

    report = make_landslide_report(
        environmental,
        [window],
    )

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecasts = load_ledger_forecasts(
        ledger_path=path,
    )

    assert forecasts[0]["horizon_seconds"] == (long_horizon)


def test_multiple_zone_forecasts(tmp_path):
    environmental = make_environmental_report()

    windows = [
        make_landslide_window(
            environmental,
            zone_id="ZONE-A",
        ),
        make_landslide_window(
            environmental,
            zone_id="ZONE-B",
        ),
    ]

    report = make_landslide_report(
        environmental,
        windows,
    )

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    forecasts = load_ledger_forecasts(
        ledger_path=path,
    )

    assert summary["inserted_forecast_count"] == 2

    assert {forecast["zone_id"] for forecast in forecasts} == {
        "ZONE-A",
        "ZONE-B",
    }


def test_future_outcome_review_eligibility(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    assert summary["new_future_outcome_review_count"] == 1

    assert forecast["future_outcome_review_eligible"] is True

    assert forecast["recorded_after_target_maturity"] is False


def test_delayed_recording_not_full_window_prospective(
    tmp_path,
):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    assert forecast["future_outcome_review_eligible"] is True

    assert forecast["full_window_prospective_at_recording"] is False


def test_full_window_prospective_recording(tmp_path):
    report = make_report()

    origin = parse_timestamp(report["forecast_origin"])

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
        recorded_at=origin,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    assert summary["new_full_window_prospective_count"] == 1

    assert forecast["full_window_prospective_at_recording"] is True


def test_late_recording_preserved(tmp_path):
    report = make_report()

    target = parse_timestamp(report["forecast_windows"][0]["target_at"])

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
        recorded_at=target + timedelta(seconds=1),
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    assert summary["new_late_forecast_count"] == 1

    assert summary["total_forecast_count"] == 1

    assert forecast["future_outcome_review_eligible"] is False

    assert forecast["recorded_after_target_maturity"] is True


def test_recording_at_target_not_prospective(tmp_path):
    report = make_report()

    target = parse_timestamp(report["forecast_windows"][0]["target_at"])

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
        recorded_at=target,
    )

    assert summary["new_late_forecast_count"] == 1

    assert summary["new_future_outcome_review_count"] == 0


def test_recording_before_inference_rejected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    with pytest.raises(
        ValueError,
        match="precedes inference",
    ):
        record(
            path,
            report,
            recorded_at=recording_time(
                report,
                seconds=-1,
            ),
        )


def test_naive_recording_time_rejected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    naive_time = recording_time(report).replace(tzinfo=None)

    with pytest.raises(
        ValueError,
        match="Timezone-aware",
    ):
        record(
            path,
            report,
            recorded_at=naive_time,
        )


def test_original_report_unchanged(tmp_path):
    report = make_report()

    before = deepcopy(report)

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    assert report == before


def test_stored_forecast_tampering_detected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    modified = deepcopy(report["forecast_windows"][0])

    modified["raw_development_score"] = 0.99

    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(
                """
                UPDATE landslide_forecasts
                SET forecast_json = ?
                """,
                (json.dumps(modified),),
            )

    with pytest.raises(ValueError):
        load_ledger_forecasts(
            ledger_path=path,
        )


def test_stored_identity_tampering_detected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(
                """
                UPDATE landslide_forecasts
                SET zone_id = ?
                """,
                ("MODIFIED-ZONE",),
            )

    with pytest.raises(
        ValueError,
        match="field mismatch",
    ):
        load_ledger_forecasts(
            ledger_path=path,
        )


def test_missing_original_report_link_detected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(
                """
                DELETE FROM forecast_report_links
                """
            )

    with pytest.raises(
        ValueError,
        match="report link missing",
    ):
        load_ledger_forecasts(
            ledger_path=path,
        )


def test_missing_ledger_rejected(tmp_path):
    path = tmp_path / "missing.sqlite3"

    with pytest.raises(FileNotFoundError):
        load_ledger_forecasts(
            ledger_path=path,
        )

    assert not path.exists()


def test_unsupported_schema_rejected(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version = 99")

    with pytest.raises(
        ValueError,
        match="Unsupported landslide ledger schema",
    ):
        record(
            path,
            report,
        )


def test_ledger_report_checksum(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    copy = deepcopy(summary)

    checksum = copy.pop("ledger_report_sha256")

    assert checksum == canonical_sha256(copy)


def test_ledger_entry_checksum(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    checksum = forecast.pop("ledger_entry_sha256")

    assert checksum == canonical_sha256(forecast)


def test_no_outcome_or_production_authorization(tmp_path):
    report = make_report()

    path = tmp_path / "forecasts.sqlite3"

    summary = record(
        path,
        report,
    )

    forecast = load_ledger_forecasts(
        ledger_path=path,
    )[0]

    assert summary["original_forecasts_modified"] is False

    assert summary["outcome_reconciliation_performed"] is False

    assert summary["automatic_retraining_authorized"] is False

    assert summary["automatic_warning_authorized"] is False

    assert summary["production_approval"] is False

    assert forecast["actual_outcome_available"] is False

    assert forecast["outcome_reconciliation_performed"] is False
