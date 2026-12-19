"""Unit tests for C3 live database snapshot execution."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from components.c3_forecasting import live_snapshot_service
from components.c3_forecasting.golden_reader import (
    GoldenDBReader,
    GoldenReadResult,
)
from components.c3_forecasting.live_feature_snapshot import (
    build_live_feature_snapshot,
)
from components.c3_forecasting.live_snapshot_service import (
    build_snapshot_summary,
    capture_database_snapshot,
    load_verified_snapshot,
    main,
    parse_forecast_origin,
    verify_snapshot_integrity,
    write_snapshot,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalTimelineBuilder,
)
from shared.enums.domain import SourceOrigin

ORIGIN = datetime(
    2026,
    12,
    19,
    10,
    0,
    tzinfo=UTC,
)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def empty_registry():
    data = load_sensor_registry().model_dump()

    data["sensors"] = []

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_snapshot():
    timeline = HistoricalTimelineBuilder().build(
        [],
        forecast_origin=ORIGIN,
        source_origins=[SOURCE],
    )

    return build_live_feature_snapshot(
        timeline=timeline,
        registry=empty_registry(),
        source_origin=SOURCE,
    )


def mock_database(monkeypatch):
    engine = Mock(spec=Engine)

    reader = Mock(spec=GoldenDBReader)

    reader.read.return_value = GoldenReadResult(
        records=[],
        rejected_records=[],
    )

    factory = Mock(return_value=engine)

    reader_factory = Mock(
        return_value=reader,
    )

    monkeypatch.setattr(
        live_snapshot_service,
        "create_database_engine",
        factory,
    )

    monkeypatch.setattr(
        live_snapshot_service,
        "GoldenDBReader",
        reader_factory,
    )

    return engine, reader, factory, reader_factory


def test_valid_snapshot_integrity():
    snapshot = make_snapshot()

    verify_snapshot_integrity(snapshot)


def test_modified_snapshot_rejected():
    snapshot = make_snapshot()

    snapshot["status"] = "MODIFIED"

    with pytest.raises(
        ValueError,
        match="integrity",
    ):
        verify_snapshot_integrity(snapshot)


def test_nested_snapshot_modification_rejected():
    snapshot = make_snapshot()

    snapshot["readiness"]["registered_sensor_count"] = 100

    with pytest.raises(ValueError):
        verify_snapshot_integrity(snapshot)


def test_missing_checksum_rejected():
    snapshot = make_snapshot()

    snapshot.pop("snapshot_sha256")

    with pytest.raises(ValueError):
        verify_snapshot_integrity(snapshot)


def test_invalid_checksum_rejected():
    snapshot = make_snapshot()

    snapshot["snapshot_sha256"] = "invalid"

    with pytest.raises(ValueError):
        verify_snapshot_integrity(snapshot)


def test_write_and_load_snapshot(tmp_path):
    snapshot = make_snapshot()

    path = tmp_path / "snapshots" / "snapshot.json"

    saved = write_snapshot(
        snapshot,
        path,
    )

    assert saved.exists()

    loaded = load_verified_snapshot(saved)

    assert loaded == snapshot


def test_existing_file_not_overwritten(tmp_path):
    path = tmp_path / "snapshot.json"

    path.write_text(
        "existing content",
        encoding="utf-8",
    )

    with pytest.raises(FileExistsError):
        write_snapshot(
            make_snapshot(),
            path,
        )

    assert (
        path.read_text(
            encoding="utf-8",
        )
        == "existing content"
    )


def test_invalid_snapshot_not_written(tmp_path):
    path = tmp_path / "snapshot.json"

    snapshot = make_snapshot()

    snapshot["status"] = "TAMPERED"

    with pytest.raises(ValueError):
        write_snapshot(
            snapshot,
            path,
        )

    assert not path.exists()


def test_load_modified_file_rejected(tmp_path):
    path = tmp_path / "snapshot.json"

    snapshot = make_snapshot()

    snapshot["status"] = "TAMPERED"

    path.write_text(
        json.dumps(snapshot),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_verified_snapshot(path)


def test_summary_contains_no_feature_rows():
    summary = build_snapshot_summary(
        make_snapshot(),
    )

    assert "feature_rows" not in summary
    assert "readiness" not in summary

    assert summary["generated_feature_row_count"] == 0


def test_summary_preserves_safety_status():
    summary = build_snapshot_summary(
        make_snapshot(),
    )

    assert not summary["predictions_generated"]
    assert not summary["forecasting_authorized"]
    assert not summary["production_approval"]


def test_utc_forecast_origin():
    result = parse_forecast_origin(
        "2026-12-19T15:30:00+05:30",
    )

    assert result == ORIGIN
    assert result.tzinfo == UTC


def test_naive_forecast_origin_rejected():
    with pytest.raises(ValueError):
        parse_forecast_origin(
            "2026-12-19T10:00:00",
        )


def test_default_forecast_origin():
    before = datetime.now(UTC)

    result = parse_forecast_origin(None)

    after = datetime.now(UTC)

    assert before <= result <= after


def test_database_capture(monkeypatch):
    engine, reader, factory, reader_factory = mock_database(monkeypatch)

    snapshot = capture_database_snapshot(
        registry=empty_registry(),
        forecast_origin=ORIGIN,
        source_origin=SOURCE,
    )

    assert snapshot["status"] == ("NO_READY_PRIMARY_SENSORS")

    factory.assert_called_once_with()

    reader_factory.assert_called_once()

    reader.read.assert_called_once_with(
        as_of=ORIGIN,
        source_origins=[SOURCE],
        start_time=ORIGIN - timedelta(days=7),
        end_time=ORIGIN,
    )

    engine.dispose.assert_called_once_with()


def test_engine_cleanup_after_reader_error(
    monkeypatch,
):
    engine, reader, _, _ = mock_database(
        monkeypatch,
    )

    reader.read.side_effect = SQLAlchemyError("Test connection failure")

    with pytest.raises(SQLAlchemyError):
        capture_database_snapshot(
            registry=empty_registry(),
            forecast_origin=ORIGIN,
            source_origin=SOURCE,
        )

    engine.dispose.assert_called_once_with()


def test_engine_cleanup_after_constructor_error(
    monkeypatch,
):
    engine, _, _, reader_factory = mock_database(monkeypatch)

    reader_factory.side_effect = ValueError("Test schema failure")

    with pytest.raises(ValueError):
        capture_database_snapshot(
            registry=empty_registry(),
            forecast_origin=ORIGIN,
            source_origin=SOURCE,
        )

    engine.dispose.assert_called_once_with()


def test_external_source_rejected_before_connection(
    monkeypatch,
):
    _, _, factory, _ = mock_database(
        monkeypatch,
    )

    with pytest.raises(ValueError):
        capture_database_snapshot(
            registry=empty_registry(),
            forecast_origin=ORIGIN,
            source_origin=SourceOrigin.EXTERNAL,
        )

    factory.assert_not_called()


def test_cli_success(
    monkeypatch,
    tmp_path,
    capsys,
):
    path = tmp_path / "snapshot.json"

    captured = make_snapshot()

    capture = Mock(
        return_value=captured,
    )

    monkeypatch.setattr(
        live_snapshot_service,
        "capture_database_snapshot",
        capture,
    )

    result = main(
        [
            "--source-origin",
            "PHYSICAL_DEMO",
            "--as-of",
            ORIGIN.isoformat(),
            "--output",
            str(path),
        ]
    )

    assert result == 0
    assert path.exists()

    assert load_verified_snapshot(path) == captured

    assert "NO_READY_PRIMARY_SENSORS" in (capsys.readouterr().out)


def test_cli_existing_output_rejected(
    monkeypatch,
    tmp_path,
):
    path = tmp_path / "snapshot.json"

    path.write_text(
        "existing",
        encoding="utf-8",
    )

    capture = Mock()

    monkeypatch.setattr(
        live_snapshot_service,
        "capture_database_snapshot",
        capture,
    )

    result = main(
        [
            "--output",
            str(path),
        ]
    )

    assert result == 1

    capture.assert_not_called()


def test_cli_connection_failure(
    monkeypatch,
    tmp_path,
    capsys,
):
    capture = Mock(side_effect=SQLAlchemyError("Test connection failure"))

    monkeypatch.setattr(
        live_snapshot_service,
        "capture_database_snapshot",
        capture,
    )

    path = tmp_path / "snapshot.json"

    result = main(
        [
            "--output",
            str(path),
        ]
    )

    assert result == 1
    assert not path.exists()

    output = capsys.readouterr()

    assert "Golden DB snapshot failed" in output.err


def test_snapshot_verification_is_non_mutating():
    snapshot = make_snapshot()

    original = deepcopy(snapshot)

    verify_snapshot_integrity(snapshot)

    assert snapshot == original
