"""Assess source-specific Golden evidence readiness for C3."""

from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from components.c3_forecasting.golden_reader import GoldenDBReader
from components.c3_forecasting.sensor_registry import (
    SensorDefinition,
    SensorRegistry,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalTimeline,
    HistoricalTimelineBuilder,
    SensorHistory,
)
from shared.enums.domain import SourceOrigin

READINESS_VERSION = "live-data-readiness-1.0.0"


class LiveReadinessConfig(BaseModel):
    """Configurable preliminary sensor data readiness policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = "1.0.0"

    lookback_seconds: int = Field(
        default=604800,
        gt=0,
    )

    minimum_eligible_points: int = Field(
        default=3,
        ge=2,
    )

    minimum_history_seconds: float = Field(
        default=1800,
        gt=0,
        allow_inf_nan=False,
    )

    minimum_eligible_fraction: float = Field(
        default=0.80,
        gt=0,
        le=1,
        allow_inf_nan=False,
    )

    fallback_maximum_age_seconds: float = Field(
        default=3600,
        gt=0,
        allow_inf_nan=False,
    )

    reporting_interval_multiplier: float = Field(
        default=3.0,
        gt=0,
        allow_inf_nan=False,
    )

    require_latest_usable: bool = True

    @model_validator(mode="after")
    def validate_policy(self):
        if self.minimum_history_seconds > self.lookback_seconds:
            raise ValueError("Minimum history must not exceed the lookback period")

        return self


def validate_forecast_origin(value: datetime) -> datetime:
    """Return a timezone-aware UTC forecast origin."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Forecast origin must be timezone-aware")

    return value.astimezone(UTC)


def validate_source_origin(
    source_origin: SourceOrigin,
) -> SourceOrigin:
    """Keep external research evidence out of the live pipeline."""

    origin = SourceOrigin(source_origin)

    if origin == SourceOrigin.EXTERNAL:
        raise ValueError("External data must use the research pipeline")

    return origin


def maximum_measurement_age(
    sensor: SensorDefinition,
    config: LiveReadinessConfig,
) -> tuple[float, str]:
    """Determine a preliminary freshness limit."""

    if sensor.interval_seconds is None:
        return (
            config.fallback_maximum_age_seconds,
            "FALLBACK_POLICY",
        )

    maximum_age = sensor.interval_seconds * config.reporting_interval_multiplier

    if not isfinite(maximum_age):
        raise ValueError("Invalid calculated freshness limit")

    return (
        maximum_age,
        "REGISTRY_INTERVAL",
    )


def assess_sensor_readiness(
    *,
    sensor: SensorDefinition,
    history: SensorHistory | None,
    registry: SensorRegistry,
    forecast_origin: datetime,
    source_origin: SourceOrigin,
    config: LiveReadinessConfig,
) -> dict[str, Any]:
    """Assess one registered sensor without performing a forecast."""

    forecast_origin = validate_forecast_origin(forecast_origin)
    source_origin = validate_source_origin(source_origin)

    history_start = forecast_origin - timedelta(
        seconds=config.lookback_seconds,
    )

    family = registry.get_family(sensor.family)

    maximum_age, freshness_policy = maximum_measurement_age(
        sensor,
        config,
    )

    if history is not None and (
        history.zone_id != sensor.zone_id
        or history.sensor_instance_id != sensor.sensor_instance_id
        or history.source_origin != source_origin
    ):
        raise ValueError("Sensor history identity mismatch")

    points = []
    excluded_count = 0

    if history is not None:
        for point in history.points:
            if (
                point.zone_id != sensor.zone_id
                or point.sensor_instance_id != sensor.sensor_instance_id
                or point.source_origin != source_origin
            ):
                raise ValueError("Historical point identity mismatch")

            observed_at = validate_forecast_origin(
                point.observed_at,
            )

            available_at = validate_forecast_origin(
                point.available_at,
            )

            stored_at = validate_forecast_origin(
                point.stored_at,
            )

            if (
                observed_at < history_start
                or observed_at > forecast_origin
                or available_at > forecast_origin
                or stored_at > forecast_origin
            ):
                excluded_count += 1
                continue

            points.append(point)

    points.sort(
        key=lambda point: (
            point.observed_at,
            point.event_id,
        )
    )

    usable_points = []
    normalization_issue_count = 0
    estimated_count = 0
    degraded_count = 0
    c2_referenced_count = 0
    usable_c2_referenced_count = 0
    usable_event_ids = set()

    for point in points:
        if point.c2_recovery_event_id is not None:
            c2_referenced_count += 1

        if point.is_estimated:
            estimated_count += 1
            degraded_count += 1
            continue

        if (
            point.is_missing
            or point.value is None
            or point.trust_label != "TRUSTED"
            or point.credibility_label
            not in {
                "CLEAN",
                "VALID_EVENT",
            }
        ):
            degraded_count += 1
            continue

        try:
            normalized_value = registry.normalize(
                zone_id=sensor.zone_id,
                sensor_instance_id=sensor.sensor_instance_id,
                device_id=point.device_id,
                value=point.value,
                unit=point.unit,
            )

        except (ValueError, LookupError):
            normalization_issue_count += 1
            continue

        if normalized_value is None:
            normalization_issue_count += 1
            continue

        if not isfinite(normalized_value):
            normalization_issue_count += 1
            continue

        usable_points.append((point, normalized_value))

        usable_event_ids.add(point.event_id)

        if point.c2_recovery_event_id is not None:
            usable_c2_referenced_count += 1

    total_points = len(points)
    eligible_count = len(usable_points)

    eligible_fraction = eligible_count / total_points if total_points else 0.0

    eligible_duration = 0.0

    if eligible_count >= 2:
        eligible_duration = (
            usable_points[-1][0].observed_at - usable_points[0][0].observed_at
        ).total_seconds()

    latest_observed_at = points[-1].observed_at if points else None

    latest_eligible_at = None
    latest_eligible_value = None
    latest_eligible_age = None

    if usable_points:
        latest_point, latest_eligible_value = usable_points[-1]

        latest_eligible_at = latest_point.observed_at

        latest_eligible_age = (forecast_origin - latest_eligible_at).total_seconds()

    latest_observation_usable = bool(points and points[-1].event_id in usable_event_ids)

    issues = []

    if not sensor.enabled:
        issues.append("SENSOR_DISABLED")

    if not points:
        issues.append("NO_OBSERVATIONS")

    else:
        if eligible_count == 0:
            issues.append("NO_ELIGIBLE_OBSERVATIONS")

        if eligible_count < config.minimum_eligible_points:
            issues.append("INSUFFICIENT_ELIGIBLE_POINTS")

        if eligible_fraction < config.minimum_eligible_fraction:
            issues.append("LOW_ELIGIBLE_FRACTION")

        if eligible_duration < config.minimum_history_seconds:
            issues.append("INSUFFICIENT_HISTORY")

        if latest_eligible_age is not None and latest_eligible_age > maximum_age:
            issues.append("STALE_ELIGIBLE_MEASUREMENT")

        if config.require_latest_usable and not latest_observation_usable:
            issues.append("LATEST_OBSERVATION_UNUSABLE")

    is_backup = sensor.backup_for_sensor_id is not None

    basic_data_ready = len(issues) == 0

    if not sensor.enabled:
        status = "DISABLED"

    elif not points:
        status = "WAITING_FOR_EVIDENCE"

    elif basic_data_ready:
        status = "DATA_READY"

    else:
        status = "DATA_NOT_READY"

    return {
        "zone_id": sensor.zone_id,
        "sensor_instance_id": sensor.sensor_instance_id,
        "device_id": sensor.device_id,
        "family": sensor.family,
        "canonical_unit": family.canonical_unit,
        "source_origin": source_origin.value,
        "enabled": sensor.enabled,
        "is_backup_sensor": is_backup,
        "backup_for_sensor_id": sensor.backup_for_sensor_id,
        "calibration_version": sensor.calibration_version,
        "configured_interval_seconds": sensor.interval_seconds,
        "maximum_age_seconds": maximum_age,
        "freshness_policy": freshness_policy,
        "total_observed_points": total_points,
        "eligible_points": eligible_count,
        "ineligible_points": total_points - eligible_count,
        "degraded_points": degraded_count,
        "estimated_points": estimated_count,
        "normalization_issue_count": normalization_issue_count,
        "excluded_points": excluded_count,
        "c2_referenced_points": c2_referenced_count,
        "usable_c2_referenced_points": (usable_c2_referenced_count),
        "eligible_observation_fraction": eligible_fraction,
        "eligible_history_duration_seconds": eligible_duration,
        "latest_observation_at": (
            latest_observed_at.isoformat() if latest_observed_at is not None else None
        ),
        "latest_eligible_at": (
            latest_eligible_at.isoformat() if latest_eligible_at is not None else None
        ),
        "latest_eligible_value": latest_eligible_value,
        "latest_eligible_age_seconds": latest_eligible_age,
        "latest_observation_usable": latest_observation_usable,
        "status": status,
        "issues": issues,
        "basic_data_ready": basic_data_ready,
        "forecasting_authorized": False,
    }


def build_live_readiness_report(
    *,
    timeline: HistoricalTimeline,
    registry: SensorRegistry,
    source_origin: SourceOrigin,
    config: LiveReadinessConfig | None = None,
    rejected_record_count: int = 0,
) -> dict[str, Any]:
    """Build a deterministic source-specific readiness report."""

    if config is None:
        config = LiveReadinessConfig()

    if rejected_record_count < 0:
        raise ValueError("Rejected record count cannot be negative")

    source_origin = validate_source_origin(source_origin)

    forecast_origin = validate_forecast_origin(
        timeline.forecast_origin,
    )

    registered_sensors = registry.list_sensors(
        enabled_only=False,
    )

    registered_keys = {
        (
            sensor.zone_id,
            sensor.sensor_instance_id,
        )
        for sensor in registered_sensors
    }

    histories = {}

    for history in timeline.histories:
        if history.source_origin != source_origin:
            continue

        key = (
            history.zone_id,
            history.sensor_instance_id,
        )

        if key in histories:
            raise ValueError(f"Duplicate history detected: {key}")

        histories[key] = history

    unknown_histories = sorted(set(histories) - registered_keys)

    sensor_reports = []

    for sensor in sorted(
        registered_sensors,
        key=lambda item: (
            item.zone_id,
            item.sensor_instance_id,
        ),
    ):
        key = (
            sensor.zone_id,
            sensor.sensor_instance_id,
        )

        sensor_reports.append(
            assess_sensor_readiness(
                sensor=sensor,
                history=histories.get(key),
                registry=registry,
                forecast_origin=forecast_origin,
                source_origin=source_origin,
                config=config,
            )
        )

    primary_reports = [
        report for report in sensor_reports if report["enabled"] and not report["is_backup_sensor"]
    ]

    ready_primaries = [report for report in primary_reports if report["basic_data_ready"]]

    enabled_backups = [
        report for report in sensor_reports if report["enabled"] and report["is_backup_sensor"]
    ]

    zones = []

    for zone_id in sorted({report["zone_id"] for report in sensor_reports}):
        zone_primaries = [report for report in primary_reports if report["zone_id"] == zone_id]

        ready = [report for report in zone_primaries if report["basic_data_ready"]]

        zones.append(
            {
                "zone_id": zone_id,
                "enabled_primary_sensors": len(zone_primaries),
                "ready_primary_sensors": len(ready),
                "all_primary_sensors_ready": bool(
                    zone_primaries and len(ready) == len(zone_primaries)
                ),
            }
        )

    primary_count = len(primary_reports)
    ready_count = len(ready_primaries)

    observation_count = sum(report["total_observed_points"] for report in primary_reports)

    if not registered_sensors:
        status = "NO_REGISTERED_SENSORS"

    elif not primary_reports:
        status = "NO_ENABLED_PRIMARY_SENSORS"

    elif observation_count == 0:
        status = "WAITING_FOR_EVIDENCE"

    elif ready_count == 0:
        status = "DATA_NOT_READY"

    elif ready_count < primary_count:
        status = "PARTIAL_DATA_READY"

    else:
        status = "DATA_READY"

    return {
        "readiness_version": READINESS_VERSION,
        "policy_version": config.policy_version,
        "registry_version": registry.version,
        "timeline_builder_version": timeline.builder_version,
        "source_origin": source_origin.value,
        "forecast_origin": forecast_origin.isoformat(),
        "history_start": (forecast_origin - timedelta(seconds=config.lookback_seconds)).isoformat(),
        "configuration": config.model_dump(mode="json"),
        "status": status,
        "registered_sensor_count": len(registered_sensors),
        "enabled_primary_sensor_count": primary_count,
        "enabled_backup_sensor_count": len(enabled_backups),
        "disabled_sensor_count": sum(not report["enabled"] for report in sensor_reports),
        "ready_primary_sensor_count": ready_count,
        "unready_primary_sensor_count": (primary_count - ready_count),
        "ready_backup_sensor_count": sum(report["basic_data_ready"] for report in enabled_backups),
        "zone_count": len(zones),
        "rejected_record_count": rejected_record_count,
        "excluded_future_count": timeline.excluded_future_count,
        "excluded_source_count": timeline.excluded_source_count,
        "duplicate_count": timeline.duplicate_count,
        "conflict_count": timeline.conflict_count,
        "unknown_history_count": len(unknown_histories),
        "unknown_histories": [
            {
                "zone_id": zone_id,
                "sensor_instance_id": sensor_id,
            }
            for zone_id, sensor_id in unknown_histories
        ],
        "any_primary_sensor_ready": ready_count > 0,
        "all_primary_sensors_ready": bool(primary_count and ready_count == primary_count),
        "reporting_schedule_coverage_assessed": False,
        "full_feature_schema_validated": False,
        "model_compatibility_validated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "zones": zones,
        "sensors": sensor_reports,
    }


def read_live_readiness(
    *,
    reader: GoldenDBReader,
    registry: SensorRegistry,
    forecast_origin: datetime,
    source_origin: SourceOrigin,
    config: LiveReadinessConfig | None = None,
) -> dict[str, Any]:
    """Read actual Golden evidence and calculate readiness."""

    if config is None:
        config = LiveReadinessConfig()

    forecast_origin = validate_forecast_origin(
        forecast_origin,
    )

    source_origin = validate_source_origin(
        source_origin,
    )

    history_start = forecast_origin - timedelta(
        seconds=config.lookback_seconds,
    )

    result = reader.read(
        as_of=forecast_origin,
        source_origins=[source_origin],
        start_time=history_start,
        end_time=forecast_origin,
    )

    timeline = HistoricalTimelineBuilder().build(
        result.records,
        forecast_origin=forecast_origin,
        source_origins=[source_origin],
    )

    return build_live_readiness_report(
        timeline=timeline,
        registry=registry,
        source_origin=source_origin,
        config=config,
        rejected_record_count=len(result.rejected_records),
    )
