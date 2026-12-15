
"""Causal environmental feature engineering for GeoNex C3."""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import fmean, pstdev
from zoneinfo import ZoneInfo

from components.c3_forecasting.feature_config import (
    FeatureConfig,
    load_feature_config,
)
from components.c3_forecasting.sensor_registry import (
    InvalidMeasurementError,
    SensorRegistry,
    UnknownSensorError,
    UnsupportedUnitError,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalTimeline,
    SensorHistory,
)
from shared.enums import SourceOrigin


FeatureValue = float | int | None


@dataclass(frozen=True, slots=True)
class NormalizedPoint:
    """Normalized measurement with quality information."""

    event_id: str

    observed_at: datetime

    value: float | None

    is_missing: bool

    is_estimated: bool

    quality_score: float | None


@dataclass(frozen=True, slots=True)
class FeatureRow:
    """Model-ready features for one registered sensor."""

    zone_id: str

    sensor_instance_id: str

    family: str

    canonical_unit: str

    source_origin: SourceOrigin

    forecast_origin: datetime

    feature_version: str

    registry_version: str

    calibration_version: str

    features: dict[str, FeatureValue]

    input_event_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FeatureIssue:
    """Preserve feature-processing errors."""

    zone_id: str

    sensor_instance_id: str

    source_origin: SourceOrigin

    event_id: str | None

    reason: str


@dataclass(frozen=True, slots=True)
class FeatureResult:
    """Collection of generated features and issues."""

    rows: tuple[FeatureRow, ...]

    issues: tuple[FeatureIssue, ...]

    @property
    def total_rows(self) -> int:

        return len(self.rows)

    @property
    def total_issues(self) -> int:

        return len(self.issues)


def calculate_trend(
    points: list[NormalizedPoint],
    minimum_points: int,
) -> float | None:
    """Calculate linear trend per hour."""

    valid_points = [
        point
        for point in points
        if point.value is not None
    ]

    if len(valid_points) < minimum_points:

        return None

    base_time = valid_points[0].observed_at

    x = [
        (
            point.observed_at - base_time
        ).total_seconds() / 3600.0
        for point in valid_points
    ]

    y = [
        float(point.value)
        for point in valid_points
    ]

    mean_x = fmean(x)

    mean_y = fmean(y)

    denominator = sum(
        (value - mean_x) ** 2
        for value in x
    )

    if denominator == 0:

        return None

    numerator = sum(
        (x_value - mean_x)
        * (y_value - mean_y)
        for x_value, y_value in zip(
            x,
            y,
            strict=True,
        )
    )

    trend = numerator / denominator

    return (
        trend
        if math.isfinite(trend)
        else None
    )


class EnvironmentalFeatureEngineer:
    """Build causal environmental sensor features."""

    def __init__(
        self,
        registry: SensorRegistry,
        config: FeatureConfig | None = None,
    ) -> None:

        self.registry = registry

        self.config = (
            config
            if config is not None
            else load_feature_config()
        )

        self.timezone = ZoneInfo(
            self.config.timezone
        )

    def _temporal_features(
        self,
        forecast_origin: datetime,
    ) -> dict[str, FeatureValue]:

        local_time = forecast_origin.astimezone(
            self.timezone
        )

        hour = (
            local_time.hour
            + local_time.minute / 60.0
            + local_time.second / 3600.0
        )

        month = local_time.month

        hour_angle = (
            2.0 * math.pi * hour / 24.0
        )

        month_angle = (
            2.0 * math.pi
            * (month - 1)
            / 12.0
        )

        return {
            "hour": hour,
            "month": month,
            "day_of_week": local_time.weekday(),
            "day_of_year": (
                local_time.timetuple().tm_yday
            ),
            "hour_sin": math.sin(hour_angle),
            "hour_cos": math.cos(hour_angle),
            "month_sin": math.sin(month_angle),
            "month_cos": math.cos(month_angle),
        }

    def _normalize_history(
        self,
        history: SensorHistory,
        forecast_origin: datetime,
    ) -> tuple[
        list[NormalizedPoint],
        list[FeatureIssue],
    ]:

        points = []

        issues = []

        for point in history.points:

            if (
                point.observed_at > forecast_origin
                or point.available_at > forecast_origin
                or point.stored_at > forecast_origin
            ):

                issues.append(
                    FeatureIssue(
                        zone_id=history.zone_id,
                        sensor_instance_id=(
                            history.sensor_instance_id
                        ),
                        source_origin=(
                            history.source_origin
                        ),
                        event_id=point.event_id,
                        reason=(
                            "Future evidence excluded"
                        ),
                    )
                )

                continue

            try:

                value = self.registry.normalize(
                    zone_id=point.zone_id,
                    sensor_instance_id=(
                        point.sensor_instance_id
                    ),
                    device_id=point.device_id,
                    value=(
                        None
                        if (
                            point.is_missing
                            or point.is_estimated
                        )
                        else point.value
                    ),
                    unit=point.unit,
                )

            except (
                InvalidMeasurementError,
                UnknownSensorError,
                UnsupportedUnitError,
            ) as error:

                value = None

                issues.append(
                    FeatureIssue(
                        zone_id=history.zone_id,
                        sensor_instance_id=(
                            history.sensor_instance_id
                        ),
                        source_origin=(
                            history.source_origin
                        ),
                        event_id=point.event_id,
                        reason=str(error),
                    )
                )

            points.append(
                NormalizedPoint(
                    event_id=point.event_id,
                    observed_at=point.observed_at,
                    value=value,
                    is_missing=value is None,
                    is_estimated=point.is_estimated,
                    quality_score=point.quality_score,
                )
            )

        points.sort(
            key=lambda point: (
                point.observed_at,
                point.event_id,
            )
        )

        return points, issues

    def _basic_features(
        self,
        points: list[NormalizedPoint],
        forecast_origin: datetime,
    ) -> dict[str, FeatureValue]:

        valid = [
            point
            for point in points
            if point.value is not None
        ]

        latest = valid[-1] if valid else None

        previous = (
            valid[-2]
            if len(valid) >= 2
            else None
        )

        latest_value = (
            latest.value
            if latest is not None
            else None
        )

        latest_age = (
            (
                forecast_origin
                - latest.observed_at
            ).total_seconds()
            if latest is not None
            else None
        )

        value_change = None

        time_gap = None

        rate_per_hour = None

        if (
            latest is not None
            and previous is not None
        ):

            value_change = (
                latest.value - previous.value
            )

            time_gap = (
                latest.observed_at
                - previous.observed_at
            ).total_seconds()

            if time_gap > 0:

                rate_per_hour = (
                    value_change
                    * 3600.0
                    / time_gap
                )

        return {
            "latest_value": latest_value,
            "latest_value_age_seconds": latest_age,
            "previous_value": (
                previous.value
                if previous is not None
                else None
            ),
            "value_change": value_change,
            "eligible_time_gap_seconds": time_gap,
            "change_per_hour": rate_per_hour,
            "has_eligible_value": int(
                latest is not None
            ),
            "latest_evidence_missing": int(
                not points
                or points[-1].is_missing
            ),
        }

    def _quality_features(
        self,
        points: list[NormalizedPoint],
    ) -> dict[str, FeatureValue]:

        valid_count = sum(
            point.value is not None
            for point in points
        )

        missing_count = (
            len(points) - valid_count
        )

        qualities = [
            point.quality_score
            for point in points
            if (
                point.value is not None
                and point.quality_score is not None
            )
        ]

        return {
            "observed_evidence_count": len(points),
            "eligible_evidence_count": valid_count,
            "degraded_evidence_count": missing_count,
            "degraded_evidence_fraction": (
                missing_count / len(points)
                if points
                else None
            ),
            "estimated_evidence_count": sum(
                point.is_estimated
                for point in points
            ),
            "mean_eligible_quality": (
                fmean(qualities)
                if qualities
                else None
            ),
        }

    def _rolling_features(
        self,
        points: list[NormalizedPoint],
        forecast_origin: datetime,
        measurement_kind: str,
    ) -> dict[str, FeatureValue]:

        features = {}

        for window in (
            self.config.rolling_windows_seconds
        ):

            start_time = (
                forecast_origin
                - timedelta(seconds=window)
            )

            window_points = [
                point
                for point in points
                if (
                    start_time
                    < point.observed_at
                    <= forecast_origin
                )
            ]

            valid_points = [
                point
                for point in window_points
                if point.value is not None
            ]

            values = [
                float(point.value)
                for point in valid_points
            ]

            prefix = f"w{window}s"

            features[
                f"{prefix}_observed_count"
            ] = len(window_points)

            features[
                f"{prefix}_eligible_count"
            ] = len(values)

            features[
                f"{prefix}_degraded_count"
            ] = (
                len(window_points)
                - len(values)
            )

            features[
                f"{prefix}_degraded_fraction"
            ] = (
                (
                    len(window_points)
                    - len(values)
                ) / len(window_points)
                if window_points
                else None
            )

            features[
                f"{prefix}_observed_span_seconds"
            ] = (
                (
                    valid_points[-1].observed_at
                    - valid_points[0].observed_at
                ).total_seconds()
                if len(valid_points) >= 2
                else None
            )

            enough_values = (
                len(values)
                >= self.config.minimum_points_for_statistics
            )

            features[
                f"{prefix}_mean"
            ] = (
                fmean(values)
                if enough_values
                else None
            )

            features[
                f"{prefix}_std"
            ] = (
                pstdev(values)
                if enough_values
                else None
            )

            features[
                f"{prefix}_min"
            ] = (
                min(values)
                if values
                else None
            )

            features[
                f"{prefix}_max"
            ] = (
                max(values)
                if values
                else None
            )

            features[
                f"{prefix}_range"
            ] = (
                max(values) - min(values)
                if enough_values
                else None
            )

            features[
                f"{prefix}_change"
            ] = (
                values[-1] - values[0]
                if enough_values
                else None
            )

            if self.config.include_trend_features:

                features[
                    f"{prefix}_trend_per_hour"
                ] = calculate_trend(
                    window_points,
                    self.config.minimum_points_for_trend,
                )

            if measurement_kind == "interval_total":

                # This is only the sum of eligible
                # reported interval values.
                # It is not yet a verified complete
                # rainfall accumulation for the window.

                features[
                    f"{prefix}_reported_amount_sum"
                ] = (
                    sum(values)
                    if values
                    else None
                )

        return features

    def transform(
        self,
        timeline: HistoricalTimeline,
    ) -> FeatureResult:
        """Convert causal histories into feature rows."""

        rows = []

        issues = []

        for history in timeline.histories:

            try:

                sensor = self.registry.get_sensor(
                    history.zone_id,
                    history.sensor_instance_id,
                )

                if not sensor.enabled:

                    raise InvalidMeasurementError(
                        "Sensor is disabled"
                    )

                family = self.registry.get_family(
                    sensor.family
                )

            except (
                UnknownSensorError,
                InvalidMeasurementError,
                ValueError,
            ) as error:

                issues.append(
                    FeatureIssue(
                        zone_id=history.zone_id,
                        sensor_instance_id=(
                            history.sensor_instance_id
                        ),
                        source_origin=(
                            history.source_origin
                        ),
                        event_id=None,
                        reason=str(error),
                    )
                )

                continue

            points, normalization_issues = (
                self._normalize_history(
                    history,
                    timeline.forecast_origin,
                )
            )

            issues.extend(
                normalization_issues
            )

            features = self._basic_features(
                points,
                timeline.forecast_origin,
            )

            if self.config.include_temporal_features:

                features.update(
                    self._temporal_features(
                        timeline.forecast_origin
                    )
                )

            if self.config.include_quality_features:

                features.update(
                    self._quality_features(points)
                )

            if self.config.include_rolling_features:

                features.update(
                    self._rolling_features(
                        points,
                        timeline.forecast_origin,
                        family.measurement_kind,
                    )
                )

            rows.append(
                FeatureRow(
                    zone_id=history.zone_id,
                    sensor_instance_id=(
                        history.sensor_instance_id
                    ),
                    family=sensor.family,
                    canonical_unit=(
                        family.canonical_unit
                    ),
                    source_origin=(
                        history.source_origin
                    ),
                    forecast_origin=(
                        timeline.forecast_origin
                    ),
                    feature_version=(
                        self.config.feature_version
                    ),
                    registry_version=(
                        self.registry.version
                    ),
                    calibration_version=(
                        sensor.calibration_version
                    ),
                    features=features,
                    input_event_ids=tuple(
                        point.event_id
                        for point in points
                    ),
                )
            )

        return FeatureResult(
            rows=tuple(rows),
            issues=tuple(issues),
        )
