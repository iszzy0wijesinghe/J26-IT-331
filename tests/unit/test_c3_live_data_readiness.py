"""Tests for C3 source-specific live data readiness."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from components.c3_forecasting.golden_reader import (
    GoldenDBReader,
    GoldenReadResult,
)
from components.c3_forecasting.live_data_readiness import (
    LiveReadinessConfig,
    build_live_readiness_report,
    maximum_measurement_age,
    read_live_readiness,
)
from components.c3_forecasting.sensor_registry import (
    SensorDefinition,
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalPoint,
    HistoricalTimeline,
    SensorHistory,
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

TEST_SOURCE = next(origin for origin in SourceOrigin if origin != SourceOrigin.EXTERNAL)


def make_sensor(
    *,
    sensor_id="SM-01",
    zone_id="ZONE-A",
    interval_seconds=600,
    enabled=True,
    backup_for=None,
):
    return SensorDefinition(
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        device_id=f"DEVICE-{sensor_id}",
        family="soil_moisture",
        input_unit="fraction",
        calibration_version="test-1",
        enabled=enabled,
        interval_seconds=interval_seconds,
        backup_for_sensor_id=backup_for,
    )


def make_registry(*sensors):
    data = load_sensor_registry().model_dump()

    data["sensors"] = [sensor.model_dump() for sensor in sensors]

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_point(
    *,
    minutes_ago,
    sensor_id="SM-01",
    zone_id="ZONE-A",
    value=0.35,
    source_origin=TEST_SOURCE,
    is_estimated=False,
    is_missing=False,
):
    observed_at = ORIGIN - timedelta(
        minutes=minutes_ago,
    )

    return HistoricalPoint(
        event_id=(f"EVENT-{zone_id}-{sensor_id}-{minutes_ago}"),
        golden_observation_id=(f"GOLD-{zone_id}-{sensor_id}-{minutes_ago}"),
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        device_id=f"DEVICE-{sensor_id}",
        observed_at=observed_at,
        available_at=observed_at,
        stored_at=observed_at,
        value=value,
        unit="fraction",
        delta_t_seconds=600,
        age_seconds=minutes_ago * 60,
        is_missing=is_missing,
        is_estimated=is_estimated,
        quality_score=1.0,
        trust_label="TRUSTED",
        credibility_label="CLEAN",
        recovery_provenance="PRIMARY",
        source_origin=source_origin,
        c4_assessment_id="C4-TEST",
        c1_assessment_id="C1-TEST",
        c2_recovery_event_id=None,
    )


def make_history(
    *points,
    sensor_id="SM-01",
    zone_id="ZONE-A",
    source_origin=TEST_SOURCE,
):
    return SensorHistory(
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        source_origin=source_origin,
        points=tuple(points),
    )


def make_timeline(*histories, **overrides):
    values = {
        "forecast_origin": ORIGIN,
        "builder_version": "test-1",
        "histories": tuple(histories),
        "excluded_future_count": 0,
        "excluded_source_count": 0,
        "duplicate_count": 0,
        "conflict_count": 0,
    }

    values.update(overrides)

    return HistoricalTimeline(**values)


def ready_history(
    *,
    sensor_id="SM-01",
    zone_id="ZONE-A",
):
    return make_history(
        *[
            make_point(
                minutes_ago=age,
                sensor_id=sensor_id,
                zone_id=zone_id,
            )
            for age in (45, 25, 5)
        ],
        sensor_id=sensor_id,
        zone_id=zone_id,
    )


def assess(timeline, registry, **kwargs):
    return build_live_readiness_report(
        timeline=timeline,
        registry=registry,
        source_origin=TEST_SOURCE,
        **kwargs,
    )


def test_default_configuration():
    config = LiveReadinessConfig()

    assert config.lookback_seconds == 604800
    assert config.minimum_eligible_points == 3
    assert config.minimum_eligible_fraction == 0.8


def test_invalid_history_policy():
    with pytest.raises(ValueError):
        LiveReadinessConfig(
            lookback_seconds=100,
            minimum_history_seconds=200,
        )


def test_invalid_fraction():
    with pytest.raises(ValueError):
        LiveReadinessConfig(
            minimum_eligible_fraction=1.5,
        )


def test_no_registered_sensors():
    result = assess(
        make_timeline(),
        make_registry(),
    )

    assert result["status"] == "NO_REGISTERED_SENSORS"
    assert result["registered_sensor_count"] == 0
    assert not result["all_primary_sensors_ready"]


def test_waiting_for_evidence():
    result = assess(
        make_timeline(),
        make_registry(make_sensor()),
    )

    assert result["status"] == "WAITING_FOR_EVIDENCE"
    assert result["ready_primary_sensor_count"] == 0


def test_ready_sensor():
    result = assess(
        make_timeline(ready_history()),
        make_registry(make_sensor()),
    )

    assert result["status"] == "DATA_READY"
    assert result["ready_primary_sensor_count"] == 1
    assert result["all_primary_sensors_ready"]


def test_eligible_history_duration():
    result = assess(
        make_timeline(ready_history()),
        make_registry(make_sensor()),
    )

    sensor = result["sensors"][0]

    assert sensor["eligible_history_duration_seconds"] == 2400


def test_insufficient_points():
    history = make_history(
        make_point(minutes_ago=5),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert "INSUFFICIENT_ELIGIBLE_POINTS" in (result["sensors"][0]["issues"])


def test_insufficient_history():
    history = make_history(
        make_point(minutes_ago=15),
        make_point(minutes_ago=10),
        make_point(minutes_ago=5),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert "INSUFFICIENT_HISTORY" in (result["sensors"][0]["issues"])


def test_dynamic_freshness():
    sensor = make_sensor(
        interval_seconds=300,
    )

    age, policy = maximum_measurement_age(
        sensor,
        LiveReadinessConfig(),
    )

    assert age == 900
    assert policy == "REGISTRY_INTERVAL"


def test_fallback_freshness():
    sensor = make_sensor(
        interval_seconds=None,
    )

    age, policy = maximum_measurement_age(
        sensor,
        LiveReadinessConfig(),
    )

    assert age == 3600
    assert policy == "FALLBACK_POLICY"


def test_stale_sensor():
    history = make_history(
        make_point(minutes_ago=100),
        make_point(minutes_ago=80),
        make_point(minutes_ago=60),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert "STALE_ELIGIBLE_MEASUREMENT" in (result["sensors"][0]["issues"])


def test_zero_value_preserved():
    history = make_history(
        make_point(minutes_ago=45),
        make_point(minutes_ago=25),
        make_point(
            minutes_ago=5,
            value=0.0,
        ),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["latest_eligible_value"] == 0.0


def test_estimated_measurement_excluded():
    history = make_history(
        make_point(minutes_ago=45),
        make_point(minutes_ago=25),
        make_point(
            minutes_ago=5,
            is_estimated=True,
        ),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    sensor = result["sensors"][0]

    assert sensor["estimated_points"] == 1
    assert sensor["eligible_points"] == 2


def test_latest_missing_measurement():
    history = make_history(
        make_point(minutes_ago=45),
        make_point(minutes_ago=35),
        make_point(minutes_ago=25),
        make_point(
            minutes_ago=5,
            value=None,
            is_missing=True,
        ),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert "LATEST_OBSERVATION_UNUSABLE" in (result["sensors"][0]["issues"])


def test_untrusted_observation_excluded():
    point = replace(
        make_point(minutes_ago=5),
        trust_label="UNTRUSTED",
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["eligible_points"] == 0


def test_anomaly_excluded():
    point = replace(
        make_point(minutes_ago=5),
        credibility_label="ANOMALY",
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["eligible_points"] == 0


def test_valid_event_accepted():
    point = replace(
        make_point(minutes_ago=5),
        credibility_label="VALID_EVENT",
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["eligible_points"] == 1


def test_wrong_unit_excluded():
    point = replace(
        make_point(minutes_ago=5),
        unit="invalid-unit",
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["normalization_issue_count"] == 1


def test_wrong_device_excluded():
    point = replace(
        make_point(minutes_ago=5),
        device_id="WRONG-DEVICE",
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["eligible_points"] == 0


def test_out_of_range_excluded():
    point = make_point(
        minutes_ago=5,
        value=1.5,
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["eligible_points"] == 0


def test_future_observation_excluded():
    history = make_history(
        make_point(minutes_ago=-5),
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    sensor = result["sensors"][0]

    assert sensor["excluded_points"] == 1
    assert sensor["eligible_points"] == 0


def test_future_availability_excluded():
    point = replace(
        make_point(minutes_ago=5),
        available_at=ORIGIN + timedelta(minutes=1),
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["excluded_points"] == 1


def test_future_persistence_excluded():
    point = replace(
        make_point(minutes_ago=5),
        stored_at=ORIGIN + timedelta(minutes=1),
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    assert result["sensors"][0]["excluded_points"] == 1


def test_c2_provenance_preserved():
    point = replace(
        make_point(minutes_ago=5),
        c2_recovery_event_id="C2-RECOVERY-001",
    )

    result = assess(
        make_timeline(make_history(point)),
        make_registry(make_sensor()),
    )

    sensor = result["sensors"][0]

    assert sensor["c2_referenced_points"] == 1
    assert sensor["usable_c2_referenced_points"] == 1


def test_disabled_sensor_excluded():
    registry = make_registry(
        make_sensor(enabled=False),
    )

    result = assess(
        make_timeline(ready_history()),
        registry,
    )

    assert result["disabled_sensor_count"] == 1
    assert result["enabled_primary_sensor_count"] == 0
    assert result["ready_primary_sensor_count"] == 0


def test_backup_sensor_separated():
    registry = make_registry(
        make_sensor(),
        make_sensor(
            sensor_id="SM-BACKUP",
            backup_for="SM-01",
        ),
    )

    result = assess(
        make_timeline(
            ready_history(sensor_id="SM-BACKUP"),
        ),
        registry,
    )

    assert result["enabled_primary_sensor_count"] == 1
    assert result["enabled_backup_sensor_count"] == 1
    assert result["ready_primary_sensor_count"] == 0
    assert result["ready_backup_sensor_count"] == 1


def test_partial_data_readiness():
    registry = make_registry(
        make_sensor(),
        make_sensor(sensor_id="SM-02"),
    )

    result = assess(
        make_timeline(ready_history()),
        registry,
    )

    assert result["status"] == "PARTIAL_DATA_READY"
    assert result["ready_primary_sensor_count"] == 1
    assert result["unready_primary_sensor_count"] == 1


def test_zone_separation():
    registry = make_registry(
        make_sensor(zone_id="ZONE-A"),
        make_sensor(zone_id="ZONE-B"),
    )

    result = assess(
        make_timeline(
            ready_history(zone_id="ZONE-A"),
        ),
        registry,
    )

    assert result["zone_count"] == 2
    assert result["zones"][0]["all_primary_sensors_ready"]
    assert not result["zones"][1]["all_primary_sensors_ready"]


def test_unknown_sensor_reported():
    history = ready_history(
        sensor_id="UNKNOWN",
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert result["unknown_history_count"] == 1


def test_external_source_rejected():
    with pytest.raises(ValueError):
        build_live_readiness_report(
            timeline=make_timeline(),
            registry=make_registry(),
            source_origin=SourceOrigin.EXTERNAL,
        )


def test_other_source_history_excluded():
    history = make_history(
        source_origin=SourceOrigin.EXTERNAL,
    )

    result = assess(
        make_timeline(history),
        make_registry(make_sensor()),
    )

    assert result["status"] == "WAITING_FOR_EVIDENCE"


def test_naive_forecast_origin_rejected():
    timeline = make_timeline(
        forecast_origin=ORIGIN.replace(tzinfo=None),
    )

    with pytest.raises(ValueError):
        assess(
            timeline,
            make_registry(),
        )


def test_duplicate_history_rejected():
    history = ready_history()

    with pytest.raises(ValueError):
        assess(
            make_timeline(history, history),
            make_registry(make_sensor()),
        )


def test_reader_integration():
    reader = Mock(spec=GoldenDBReader)

    reader.read.return_value = GoldenReadResult(
        records=[],
        rejected_records=[],
    )

    result = read_live_readiness(
        reader=reader,
        registry=make_registry(make_sensor()),
        forecast_origin=ORIGIN,
        source_origin=TEST_SOURCE,
    )

    assert result["status"] == "WAITING_FOR_EVIDENCE"

    reader.read.assert_called_once_with(
        as_of=ORIGIN,
        source_origins=[TEST_SOURCE],
        start_time=ORIGIN - timedelta(days=7),
        end_time=ORIGIN,
    )


def test_rejected_record_count():
    result = assess(
        make_timeline(),
        make_registry(),
        rejected_record_count=5,
    )

    assert result["rejected_record_count"] == 5


def test_conflict_count_preserved():
    result = assess(
        make_timeline(conflict_count=2),
        make_registry(),
    )

    assert result["conflict_count"] == 2


def test_no_automatic_forecast_approval():
    result = assess(
        make_timeline(ready_history()),
        make_registry(make_sensor()),
    )

    assert result["all_primary_sensors_ready"]
    assert not result["forecasting_authorized"]
    assert not result["model_compatibility_validated"]


def test_no_production_approval():
    result = assess(
        make_timeline(ready_history()),
        make_registry(make_sensor()),
    )

    assert not result["production_approval"]
    assert not result["automatic_warning_authorized"]


def test_deterministic_report():
    timeline = make_timeline(ready_history())
    registry = make_registry(make_sensor())

    first = assess(timeline, registry)
    second = assess(timeline, registry)

    assert first == second
