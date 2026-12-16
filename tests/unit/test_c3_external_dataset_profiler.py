"""Tests for C3 external historical dataset profiling."""

import pytest

from components.c3_forecasting.external_dataset_profiler import (
    profile_csv,
)


def create_csv(tmp_path, content):

    path = tmp_path / "historical.csv"

    path.write_text(
        content,
        encoding="utf-8",
    )

    return path


def sample_csv(tmp_path):

    return create_csv(
        tmp_path,
        "timestamp,moisture,rainfall\n"
        "2025-01-01 08:00:00,0.40,0\n"
        "2025-01-01 08:15:00,0.50,10\n"
        "2025-01-01 08:30:00,0.60,20\n"
        "2025-01-01 08:45:00,NA,30\n",
    )


def get_column(result, name):

    return next(item for item in result["columns"] if item["column"] == name)


def test_row_count(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    assert result["rows_read"] == 4

    assert result["valid_rows"] == 4


def test_column_count(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    assert result["column_count"] == 3


def test_missing_values(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    moisture = get_column(
        result,
        "moisture",
    )

    assert moisture["missing_count"] == 1

    assert moisture["missing_fraction"] == 0.25


def test_numeric_statistics(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    moisture = get_column(
        result,
        "moisture",
    )

    assert moisture["minimum"] == 0.40

    assert moisture["maximum"] == 0.60

    assert moisture["mean"] == pytest.approx(0.50)

    assert moisture["numeric_count"] == 3


def test_standard_deviation(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    moisture = get_column(
        result,
        "moisture",
    )

    assert moisture["standard_deviation"] == pytest.approx(0.08164965809)


def test_zero_is_not_missing(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    rainfall = get_column(
        result,
        "rainfall",
    )

    assert rainfall["minimum"] == 0.0

    assert rainfall["missing_count"] == 0


def test_text_column(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    timestamp = get_column(
        result,
        "timestamp",
    )

    assert timestamp["text_count"] == 4

    assert timestamp["numeric_count"] == 0


def test_non_finite_values(tmp_path):

    path = create_csv(
        tmp_path,
        "value\ninf\n-inf\nNaN\n",
    )

    result = profile_csv(path)

    value = get_column(
        result,
        "value",
    )

    assert value["non_finite_count"] == 2

    assert value["missing_count"] == 1

    assert value["mean"] is None


def test_malformed_rows(tmp_path):

    path = create_csv(
        tmp_path,
        "timestamp,value\n2025-01-01,10\n2025-01-02\n",
    )

    result = profile_csv(path)

    assert result["valid_rows"] == 1

    assert result["malformed_rows"] == 1


def test_duplicate_headers(tmp_path):

    path = create_csv(
        tmp_path,
        "value,value\n1,2\n",
    )

    with pytest.raises(
        ValueError,
        match="Duplicate CSV columns",
    ):
        profile_csv(path)


def test_maximum_rows(tmp_path):

    result = profile_csv(
        sample_csv(tmp_path),
        maximum_rows=2,
    )

    assert result["rows_read"] == 2

    assert result["truncated"] is True


def test_exact_row_limit_not_truncated(tmp_path):

    result = profile_csv(
        sample_csv(tmp_path),
        maximum_rows=4,
    )

    assert result["truncated"] is False


def test_file_identity(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    assert len(result["source_file_sha256"]) == 64


def test_empty_dataset(tmp_path):

    path = create_csv(
        tmp_path,
        "timestamp,value\n",
    )

    result = profile_csv(path)

    assert result["rows_read"] == 0

    assert result["first_record"] is None


def test_semicolon_delimiter(tmp_path):

    path = create_csv(
        tmp_path,
        "timestamp;value\n2025-01-01;5\n",
    )

    result = profile_csv(
        path,
        delimiter=";",
    )

    assert result["column_count"] == 2

    assert result["valid_rows"] == 1


def test_no_automatic_approval(tmp_path):

    result = profile_csv(sample_csv(tmp_path))

    assert result["production_approval"] is False

    assert result["measurement_units_verified"] is False

    assert result["timestamp_semantics_verified"] is False
