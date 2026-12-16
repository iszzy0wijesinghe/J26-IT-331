"""Tests for historical timestamp auditing."""

import pytest

from components.c3_forecasting.external_timestamp_audit import (
    audit_timestamps,
)


def create_csv(tmp_path, timestamps):

    path = tmp_path / "historical.csv"

    content = "timestamp,value\n"

    content += "".join(f"{timestamp},0.5\n" for timestamp in timestamps)

    path.write_text(
        content,
        encoding="utf-8",
    )

    return path


def audit(tmp_path, timestamps, **kwargs):

    return audit_timestamps(
        create_csv(
            tmp_path,
            timestamps,
        ),
        timestamp_column="timestamp",
        **kwargs,
    )


def test_regular_sampling(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:30:00",
            "2025-01-01 01:00:00",
        ],
    )

    assert result["unique_timestamps"] == 3

    assert result["dominant_interval_seconds"] == 1800

    assert result["gap_count"] == 0


def test_five_minute_sampling(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:05:00",
            "2025-01-01 00:10:00",
        ],
    )

    assert result["dominant_interval_seconds"] == 300


def test_missing_timestamp_slots(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:30:00",
            "2025-01-01 02:00:00",
        ],
        expected_interval_seconds=1800,
    )

    assert result["gap_count"] == 1

    assert result["implied_missing_slots"] == 2


def test_duplicate_timestamp(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:00:00",
            "2025-01-01 00:30:00",
        ],
    )

    assert result["duplicate_timestamps"] == 1

    assert result["unique_timestamps"] == 2


def test_out_of_order_records(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 01:00:00",
            "2025-01-01 00:30:00",
            "2025-01-01 00:00:00",
        ],
    )

    assert result["out_of_order_transitions"] == 2

    assert result["earliest_timestamp"] == ("2025-01-01T00:00:00")


def test_invalid_timestamps(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "invalid",
            "",
        ],
    )

    assert result["valid_timestamps"] == 1

    assert result["invalid_timestamps"] == 2


def test_timezone_aware_timestamps(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00+00:00",
            "2025-01-01 00:30:00+00:00",
        ],
    )

    assert result["timezone_aware_count"] == 2

    assert result["timezone_naive_count"] == 0

    assert result["timezone_offsets_seconds"] == {"0.0": 2}


def test_naive_timestamps(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:30:00",
        ],
    )

    assert result["timezone_naive_count"] == 2

    assert result["timezone_aware_count"] == 0


def test_mixed_timezone_timestamps_rejected(tmp_path):

    with pytest.raises(
        ValueError,
        match="Mixed timezone-aware",
    ):
        audit(
            tmp_path,
            [
                "2025-01-01 00:00:00+00:00",
                "2025-01-01 00:30:00",
            ],
        )


def test_explicit_expected_interval(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 01:00:00",
        ],
        expected_interval_seconds=1800,
    )

    assert result["dominant_interval_seconds"] == 3600

    assert result["expected_interval_seconds"] == 1800

    assert result["implied_missing_slots"] == 1


def test_invalid_expected_interval(tmp_path):

    with pytest.raises(ValueError):
        audit(
            tmp_path,
            ["2025-01-01 00:00:00"],
            expected_interval_seconds=0,
        )


def test_irregular_interval(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:30:00",
            "2025-01-01 01:01:00",
        ],
        expected_interval_seconds=1800,
    )

    assert result["irregular_interval_count"] == 1

    assert result["off_grid_gap_count"] == 1


def test_largest_gap_report(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:30:00",
            "2025-01-01 02:00:00",
            "2025-01-01 05:00:00",
        ],
        expected_interval_seconds=1800,
    )

    assert result["largest_gaps"][0]["gap_seconds"] == 10800


def test_empty_dataset(tmp_path):

    result = audit(
        tmp_path,
        [],
    )

    assert result["unique_timestamps"] == 0

    assert result["earliest_timestamp"] is None

    assert result["dominant_interval_seconds"] is None


def test_missing_timestamp_column(tmp_path):

    path = create_csv(
        tmp_path,
        ["2025-01-01 00:00:00"],
    )

    with pytest.raises(ValueError):
        audit_timestamps(
            path,
            timestamp_column="unknown",
        )


def test_historical_span(tmp_path):

    result = audit(
        tmp_path,
        [
            "2025-01-01 00:00:00",
            "2025-01-03 00:00:00",
        ],
    )

    assert result["span_days"] == 2.0


def test_no_automatic_production_approval(tmp_path):

    result = audit(
        tmp_path,
        ["2025-01-01 00:00:00"],
    )

    assert result["production_approval"] is False

    assert result["timestamp_semantics_verified"] is False
