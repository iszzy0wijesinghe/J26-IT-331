"""Retrospective environmental features for GeoNex C3."""

import hashlib
import json
import math
from datetime import timedelta
from statistics import fmean, pstdev
from zoneinfo import ZoneInfo

from components.c3_forecasting.feature_config import (
    FeatureConfig,
    load_feature_config,
)
from components.c3_forecasting.feature_engineering import (
    FeatureRow,
    FeatureValue,
    NormalizedPoint,
    calculate_trend,
)
from components.c3_forecasting.historical_replay import (
    ReplaySensorHistory,
    ReplaySnapshot,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)
from shared.enums import SourceOrigin

REPLAY_FEATURE_VERSION = "replay-1.0.0"


def configuration_digest(config) -> str:
    """Calculate a deterministic configuration identity."""

    payload = json.dumps(
        config.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(payload).hexdigest()


class ReplayFeatureEngineer:
    """Generate features from external research snapshots."""

    def __init__(
        self,
        registry: SensorRegistry,
        config: FeatureConfig | None = None,
    ) -> None:

        self.registry = registry

        self.config = config if config is not None else load_feature_config()

        self.registry_sha256 = configuration_digest(registry.config)

        self.feature_config_sha256 = configuration_digest(self.config)

    def _validate_history(
        self,
        history: ReplaySensorHistory,
    ) -> None:

        sensor = self.registry.get_sensor(
            history.zone_id,
            history.sensor_instance_id,
        )

        family = self.registry.get_family(sensor.family)

        if not sensor.enabled:
            raise ValueError("Retrospective sensor is disabled")

        if (
            sensor.device_id != history.device_id
            or sensor.family != history.family
            or sensor.calibration_version != history.calibration_version
            or family.canonical_unit != history.canonical_unit
        ):
            raise ValueError("Retrospective sensor metadata mismatch")

        for point in history.points:
            observation = point.observation

            if observation.registry_version != self.registry.version:
                raise ValueError("Retrospective registry version mismatch")

            value = point.value

            if value is None:
                continue

            if not math.isfinite(value):
                raise ValueError("Non-finite retrospective measurement")

            if family.minimum is not None and value < family.minimum:
                raise ValueError("Measurement below physical bounds")

            if family.maximum is not None and value > family.maximum:
                raise ValueError("Measurement above physical bounds")

    def _transform_history(
        self,
        snapshot: ReplaySnapshot,
        history: ReplaySensorHistory,
    ) -> FeatureRow:

        self._validate_history(history)

        origin = snapshot.forecast_origin

        for point in history.points:
            if point.observed_at > origin or point.assumed_available_at > origin:
                raise ValueError("Future evidence in retrospective inputs")

        eligible = history.eligible_points

        latest = eligible[-1] if eligible else None

        previous = eligible[-2] if len(eligible) >= 2 else None

        latest_value = latest.value if latest is not None else None

        previous_value = previous.value if previous is not None else None

        age = (origin - latest.observed_at).total_seconds() if latest is not None else None

        gap = (
            (latest.observed_at - previous.observed_at).total_seconds()
            if latest is not None and previous is not None
            else None
        )

        change = (
            latest_value - previous_value
            if latest_value is not None and previous_value is not None
            else None
        )

        change_per_hour = (
            change / (gap / 3600.0) if change is not None and gap is not None and gap > 0 else None
        )

        features: dict[str, FeatureValue] = {
            "latest_value": latest_value,
            "latest_value_age_seconds": age,
            "previous_value": previous_value,
            "value_change": change,
            "eligible_time_gap_seconds": gap,
            "change_per_hour": change_per_hour,
            "has_eligible_value": int(latest is not None),
            "latest_evidence_missing": int(
                not history.points or not history.points[-1].is_eligible
            ),
        }

        if self.config.include_temporal_features:
            local = origin.astimezone(ZoneInfo(self.config.timezone))

            hour = local.hour + local.minute / 60.0 + local.second / 3600.0

            month = local.month

            features.update(
                {
                    "hour": hour,
                    "month": month,
                    "day_of_week": local.weekday(),
                    "day_of_year": (local.timetuple().tm_yday),
                    "hour_sin": math.sin(2 * math.pi * hour / 24),
                    "hour_cos": math.cos(2 * math.pi * hour / 24),
                    "month_sin": math.sin(2 * math.pi * (month - 1) / 12),
                    "month_cos": math.cos(2 * math.pi * (month - 1) / 12),
                }
            )

        if self.config.include_quality_features:
            total = len(history.points)

            unavailable = history.unavailable_count

            features.update(
                {
                    "observed_evidence_count": total,
                    "eligible_evidence_count": (history.eligible_count),
                    "degraded_evidence_count": (unavailable),
                    "degraded_evidence_fraction": (unavailable / total if total else None),
                    "estimated_evidence_count": 0,
                    # External observations have no
                    # authenticated C1 quality score.
                    "mean_eligible_quality": None,
                }
            )

        if self.config.include_rolling_features:
            family = self.registry.get_family(history.family)

            for window in self.config.rolling_windows_seconds:
                start = origin - timedelta(seconds=window)

                observed = [
                    point for point in history.points if start < point.observed_at <= origin
                ]

                valid = [point for point in observed if point.is_eligible]

                values = [point.value for point in valid]

                count = len(values)

                observed_count = len(observed)

                degraded_count = observed_count - count

                enough = count >= self.config.minimum_points_for_statistics

                prefix = f"w{window}s"

                features.update(
                    {
                        f"{prefix}_observed_count": (observed_count),
                        f"{prefix}_eligible_count": count,
                        f"{prefix}_degraded_count": (degraded_count),
                        f"{prefix}_degraded_fraction": (
                            degraded_count / observed_count if observed_count else None
                        ),
                        f"{prefix}_observed_span_seconds": (
                            (valid[-1].observed_at - valid[0].observed_at).total_seconds()
                            if valid
                            else None
                        ),
                        f"{prefix}_mean": (fmean(values) if enough else None),
                        f"{prefix}_std": (pstdev(values) if enough else None),
                        f"{prefix}_min": (min(values) if enough else None),
                        f"{prefix}_max": (max(values) if enough else None),
                        f"{prefix}_range": (max(values) - min(values) if enough else None),
                        f"{prefix}_change": (values[-1] - values[0] if enough else None),
                    }
                )

                if self.config.include_trend_features:
                    normalized = [
                        NormalizedPoint(
                            event_id=(point.observation.observation_id),
                            observed_at=point.observed_at,
                            value=point.value,
                            is_missing=False,
                            is_estimated=False,
                            quality_score=None,
                        )
                        for point in valid
                    ]

                    features[f"{prefix}_trend_per_hour"] = calculate_trend(
                        normalized,
                        self.config.minimum_points_for_trend,
                    )

                if family.measurement_kind == "interval_total":
                    features[f"{prefix}_reported_amount_sum"] = (
                        math.fsum(values) if values else None
                    )

        return FeatureRow(
            zone_id=history.zone_id,
            sensor_instance_id=(history.sensor_instance_id),
            family=history.family,
            canonical_unit=history.canonical_unit,
            source_origin=SourceOrigin.EXTERNAL,
            forecast_origin=origin,
            feature_version=REPLAY_FEATURE_VERSION,
            registry_version=self.registry.version,
            calibration_version=(history.calibration_version),
            features=features,
            input_event_ids=tuple(point.observation.observation_id for point in history.points),
        )

    def transform(
        self,
        snapshot: ReplaySnapshot,
    ) -> tuple[FeatureRow, ...]:
        """Transform retrospective sensor histories."""

        if (
            snapshot.source_origin != SourceOrigin.EXTERNAL
            or snapshot.assessment_context != "RETROSPECTIVE"
        ):
            raise ValueError("Retrospective snapshot required")

        history_seconds = (snapshot.forecast_origin - snapshot.history_start).total_seconds()

        if self.config.include_rolling_features and history_seconds < max(
            self.config.rolling_windows_seconds
        ):
            raise ValueError("Replay lookback does not cover feature windows")

        return tuple(
            self._transform_history(
                snapshot,
                history,
            )
            for history in snapshot.histories
        )
