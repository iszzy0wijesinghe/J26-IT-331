"""Build versioned live C3 feature snapshots from Golden evidence."""

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from math import isfinite
from typing import Any

from components.c3_forecasting.feature_config import (
    FeatureConfig,
    load_feature_config,
)
from components.c3_forecasting.feature_engineering import (
    EnvironmentalFeatureEngineer,
    FeatureRow,
)
from components.c3_forecasting.golden_reader import GoldenDBReader
from components.c3_forecasting.live_data_readiness import (
    LiveReadinessConfig,
    build_live_readiness_report,
    validate_forecast_origin,
    validate_source_origin,
)
from components.c3_forecasting.sensor_registry import SensorRegistry
from components.c3_forecasting.timeline_builder import (
    HistoricalTimeline,
    HistoricalTimelineBuilder,
)
from shared.enums.domain import SourceOrigin

LIVE_FEATURE_SNAPSHOT_VERSION = "live-feature-snapshot-1.0.0"


def canonical_sha256(value: Any) -> str:
    """Calculate a deterministic JSON content checksum."""

    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def validate_lookback(
    readiness_config: LiveReadinessConfig,
    feature_config: FeatureConfig,
) -> None:
    """Ensure that the query covers configured rolling windows."""

    if not feature_config.include_rolling_features:
        return

    windows = feature_config.rolling_windows_seconds

    if windows and (readiness_config.lookback_seconds < max(windows)):
        raise ValueError("Readiness lookback does not cover feature windows")


def validate_feature_values(
    features: dict[str, Any],
) -> None:
    """Reject malformed or non-finite feature values."""

    for name, value in features.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid feature name")

        if value is None:
            continue

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Invalid numeric feature: {name}")

        if not isfinite(value):
            raise ValueError(f"Non-finite feature: {name}")


def select_ready_timeline(
    *,
    timeline: HistoricalTimeline,
    readiness_report: dict[str, Any],
    source_origin: SourceOrigin,
    lookback_seconds: int,
) -> HistoricalTimeline:
    """Select ready primary sensors without mixing data sources."""

    forecast_origin = validate_forecast_origin(
        timeline.forecast_origin,
    )

    source_origin = validate_source_origin(
        source_origin,
    )

    if readiness_report["source_origin"] != source_origin.value:
        raise ValueError("Readiness source mismatch")

    if datetime.fromisoformat(readiness_report["forecast_origin"]) != forecast_origin:
        raise ValueError("Readiness forecast origin mismatch")

    history_start = forecast_origin - timedelta(
        seconds=lookback_seconds,
    )

    ready_keys = {
        (
            sensor["zone_id"],
            sensor["sensor_instance_id"],
        )
        for sensor in readiness_report["sensors"]
        if sensor["enabled"] and not sensor["is_backup_sensor"] and sensor["basic_data_ready"]
    }

    selected_histories = []

    for history in timeline.histories:
        if history.source_origin != source_origin:
            continue

        key = (
            history.zone_id,
            history.sensor_instance_id,
        )

        if key not in ready_keys:
            continue

        known_points = []

        for point in history.points:
            if (
                point.zone_id != history.zone_id
                or point.sensor_instance_id != history.sensor_instance_id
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
                continue

            known_points.append(point)

        known_points.sort(
            key=lambda point: (
                point.observed_at,
                point.event_id,
            )
        )

        rebuilt_points = []
        previous_time = None

        for point in known_points:
            delta_seconds = (
                0.0
                if previous_time is None
                else (point.observed_at - previous_time).total_seconds()
            )

            rebuilt_points.append(
                replace(
                    point,
                    delta_t_seconds=delta_seconds,
                    age_seconds=(forecast_origin - point.observed_at).total_seconds(),
                )
            )

            previous_time = point.observed_at

        selected_histories.append(
            replace(
                history,
                points=tuple(rebuilt_points),
            )
        )

    selected_histories.sort(
        key=lambda history: (
            history.zone_id,
            history.sensor_instance_id,
        )
    )

    return replace(
        timeline,
        forecast_origin=forecast_origin,
        histories=tuple(selected_histories),
    )


def serialize_feature_row(
    *,
    row: FeatureRow,
    registry: SensorRegistry,
    forecast_origin: datetime,
    source_origin: SourceOrigin,
    allowed_event_ids: set[str],
) -> dict[str, Any]:
    """Validate feature metadata and preserve input evidence."""

    if row.source_origin != source_origin:
        raise ValueError("Feature row source mismatch")

    if row.forecast_origin != forecast_origin:
        raise ValueError("Feature row forecast origin mismatch")

    sensor = registry.get_sensor(
        row.zone_id,
        row.sensor_instance_id,
    )

    family = registry.get_family(sensor.family)

    if not sensor.enabled:
        raise ValueError("Feature row uses a disabled sensor")

    if sensor.backup_for_sensor_id is not None:
        raise ValueError("Unexpected standalone backup feature row")

    if row.family != sensor.family:
        raise ValueError("Feature row family mismatch")

    if row.canonical_unit != family.canonical_unit:
        raise ValueError("Feature row canonical unit mismatch")

    if row.registry_version != registry.version:
        raise ValueError("Feature row registry version mismatch")

    if row.calibration_version != sensor.calibration_version:
        raise ValueError("Feature row calibration version mismatch")

    if not row.input_event_ids:
        raise ValueError("Feature row has no evidence provenance")

    if not set(row.input_event_ids).issubset(allowed_event_ids):
        raise ValueError("Feature row references unavailable evidence")

    validate_feature_values(row.features)

    feature_names = sorted(row.features)

    return {
        "zone_id": row.zone_id,
        "sensor_instance_id": row.sensor_instance_id,
        "family": row.family,
        "canonical_unit": row.canonical_unit,
        "source_origin": row.source_origin.value,
        "forecast_origin": row.forecast_origin.isoformat(),
        "feature_version": row.feature_version,
        "registry_version": row.registry_version,
        "calibration_version": row.calibration_version,
        "feature_count": len(feature_names),
        "available_feature_count": sum(value is not None for value in row.features.values()),
        "missing_feature_count": sum(value is None for value in row.features.values()),
        "feature_names": feature_names,
        "features": {name: row.features[name] for name in feature_names},
        "feature_schema_sha256": canonical_sha256(
            feature_names,
        ),
        "input_event_ids": list(row.input_event_ids),
        "input_event_count": len(row.input_event_ids),
    }


def build_live_feature_snapshot(
    *,
    timeline: HistoricalTimeline,
    registry: SensorRegistry,
    source_origin: SourceOrigin,
    readiness_config: LiveReadinessConfig | None = None,
    feature_config: FeatureConfig | None = None,
    rejected_record_count: int = 0,
) -> dict[str, Any]:
    """Generate preliminary features from ready primary sensors."""

    if readiness_config is None:
        readiness_config = LiveReadinessConfig()

    if feature_config is None:
        feature_config = load_feature_config()

    source_origin = validate_source_origin(
        source_origin,
    )

    forecast_origin = validate_forecast_origin(
        timeline.forecast_origin,
    )

    validate_lookback(
        readiness_config,
        feature_config,
    )

    readiness = build_live_readiness_report(
        timeline=timeline,
        registry=registry,
        source_origin=source_origin,
        config=readiness_config,
        rejected_record_count=rejected_record_count,
    )

    selected_timeline = select_ready_timeline(
        timeline=timeline,
        readiness_report=readiness,
        source_origin=source_origin,
        lookback_seconds=readiness_config.lookback_seconds,
    )

    allowed_inputs = {
        (
            history.zone_id,
            history.sensor_instance_id,
        ): {point.event_id for point in history.points}
        for history in selected_timeline.histories
    }

    rows = []
    feature_issue_count = 0

    if selected_timeline.histories:
        engineer = EnvironmentalFeatureEngineer(
            registry=registry,
            config=feature_config,
        )

        feature_result = engineer.transform(
            selected_timeline,
        )

        feature_issue_count = feature_result.total_issues

        seen_keys = set()

        for row in feature_result.rows:
            key = (
                row.zone_id,
                row.sensor_instance_id,
            )

            if key not in allowed_inputs:
                raise ValueError("Feature row uses an unselected sensor")

            if key in seen_keys:
                raise ValueError("Duplicate feature row detected")

            seen_keys.add(key)

            rows.append(
                serialize_feature_row(
                    row=row,
                    registry=registry,
                    forecast_origin=forecast_origin,
                    source_origin=source_origin,
                    allowed_event_ids=allowed_inputs[key],
                )
            )

    rows.sort(
        key=lambda row: (
            row["zone_id"],
            row["sensor_instance_id"],
        )
    )

    requested_count = len(selected_timeline.histories)
    generated_count = len(rows)

    if requested_count == 0:
        status = "NO_READY_PRIMARY_SENSORS"

    elif generated_count == 0:
        status = "NO_FEATURE_ROWS"

    elif generated_count < requested_count:
        status = "PARTIAL_FEATURES"

    elif feature_issue_count > 0:
        status = "FEATURES_WITH_ISSUES"

    else:
        status = "FEATURES_AVAILABLE"

    report = {
        "snapshot_version": LIVE_FEATURE_SNAPSHOT_VERSION,
        "source_origin": source_origin.value,
        "assessment_context": "SOURCE_SCOPED_PRELIMINARY_FEATURES",
        "forecast_origin": forecast_origin.isoformat(),
        "history_start": (
            forecast_origin - timedelta(seconds=readiness_config.lookback_seconds)
        ).isoformat(),
        "registry_version": registry.version,
        "registry_sha256": canonical_sha256(registry.config.model_dump(mode="json")),
        "feature_config_sha256": canonical_sha256(feature_config.model_dump(mode="json")),
        "readiness_policy_sha256": canonical_sha256(readiness_config.model_dump(mode="json")),
        "timeline_builder_version": timeline.builder_version,
        "status": status,
        "registered_sensor_count": readiness["registered_sensor_count"],
        "ready_primary_sensor_count": readiness["ready_primary_sensor_count"],
        "selected_sensor_count": requested_count,
        "generated_feature_row_count": generated_count,
        "feature_issue_count": feature_issue_count,
        "total_available_features": sum(row["available_feature_count"] for row in rows),
        "total_missing_features": sum(row["missing_feature_count"] for row in rows),
        "source_evidence_point_count": (selected_timeline.total_points),
        "rejected_record_count": rejected_record_count,
        "readiness": readiness,
        "feature_rows": rows,
        "cross_sensor_features_generated": False,
        "reporting_schedule_coverage_assessed": False,
        "full_feature_schema_validated": False,
        "model_compatibility_validated": False,
        "predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["snapshot_sha256"] = canonical_sha256(
        report,
    )

    return report


def read_live_feature_snapshot(
    *,
    reader: GoldenDBReader,
    registry: SensorRegistry,
    forecast_origin: datetime,
    source_origin: SourceOrigin,
    readiness_config: LiveReadinessConfig | None = None,
    feature_config: FeatureConfig | None = None,
) -> dict[str, Any]:
    """Read the Golden DB once and generate a feature snapshot."""

    if readiness_config is None:
        readiness_config = LiveReadinessConfig()

    if feature_config is None:
        feature_config = load_feature_config()

    source_origin = validate_source_origin(
        source_origin,
    )

    forecast_origin = validate_forecast_origin(
        forecast_origin,
    )

    validate_lookback(
        readiness_config,
        feature_config,
    )

    history_start = forecast_origin - timedelta(
        seconds=readiness_config.lookback_seconds,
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

    return build_live_feature_snapshot(
        timeline=timeline,
        registry=registry,
        source_origin=source_origin,
        readiness_config=readiness_config,
        feature_config=feature_config,
        rejected_record_count=len(result.rejected_records),
    )
