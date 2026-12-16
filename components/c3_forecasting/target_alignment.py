"""Irregular-time retrospective target alignment for GeoNex C3."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
    ReplayPoint,
)


class TargetAlignmentStatus(StrEnum):
    MATCHED = "MATCHED"

    NO_ELIGIBLE_TARGET = "NO_ELIGIBLE_TARGET"

    NOT_MATURED = "NOT_MATURED"

    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class AlignedTarget:
    """Future measurement matched to a requested horizon."""

    zone_id: str

    sensor_instance_id: str

    forecast_origin: datetime

    requested_target_at: datetime

    requested_horizon_seconds: int

    alignment_policy: str

    tolerance_seconds: int

    status: TargetAlignmentStatus

    point: ReplayPoint | None = None

    reason: str | None = None

    @property
    def is_matched(self) -> bool:

        return self.status == TargetAlignmentStatus.MATCHED and self.point is not None

    @property
    def actual_target_at(self) -> datetime | None:

        return self.point.observed_at if self.point is not None else None

    @property
    def target_value(self) -> float | None:

        return self.point.value if self.point is not None else None

    @property
    def alignment_error_seconds(self) -> float | None:

        if self.point is None:
            return None

        return (self.point.observed_at - self.requested_target_at).total_seconds()

    @property
    def actual_horizon_seconds(self) -> float | None:

        if self.point is None:
            return None

        return (self.point.observed_at - self.forecast_origin).total_seconds()

    @property
    def target_observation_id(self) -> str | None:

        return self.point.observation.observation_id if self.point is not None else None


class TargetAlignmentEngine:
    """Find eligible future observations without interpolation."""

    def __init__(
        self,
        replay: HistoricalReplayEngine,
    ) -> None:

        self.replay = replay

        self.config = replay.config

    def align(
        self,
        *,
        zone_id: str,
        sensor_instance_id: str,
        forecast_origin: datetime,
        horizon_seconds: int,
        label_cutoff: datetime,
    ) -> AlignedTarget:

        validate_timestamp(
            forecast_origin,
            "forecast_origin",
        )

        validate_timestamp(
            label_cutoff,
            "label_cutoff",
        )

        if type(horizon_seconds) is not int or horizon_seconds <= 0:
            raise ValueError("Prediction horizon must be positive")

        if horizon_seconds not in self.config.candidate_horizons_seconds:
            raise ValueError("Prediction horizon is not configured")

        requested_at = forecast_origin + timedelta(seconds=horizon_seconds)

        policy = self.config.target_alignment_policy

        tolerance = timedelta(seconds=self.config.target_tolerance_seconds)

        def result(
            status: TargetAlignmentStatus,
            point: ReplayPoint | None = None,
            reason: str | None = None,
        ) -> AlignedTarget:

            return AlignedTarget(
                zone_id=zone_id,
                sensor_instance_id=sensor_instance_id,
                forecast_origin=forecast_origin,
                requested_target_at=requested_at,
                requested_horizon_seconds=horizon_seconds,
                alignment_policy=policy,
                tolerance_seconds=(self.config.target_tolerance_seconds),
                status=status,
                point=point,
                reason=reason,
            )

        if policy == "EXACT":
            lower = requested_at

            upper = requested_at

        elif policy == "FORWARD":
            lower = requested_at

            upper = requested_at + tolerance

        else:
            lower = requested_at - tolerance

            upper = requested_at + tolerance

        delay = timedelta(seconds=self.config.assumed_availability_delay_seconds)

        # Require the complete search window to have
        # matured before selecting a target.

        if upper + delay > label_cutoff:
            return result(
                TargetAlignmentStatus.NOT_MATURED,
                reason=("Full target search window has not matured"),
            )

        candidates = self.replay.target_candidates(
            zone_id,
            sensor_instance_id,
            start_time=lower,
            end_time=upper,
        )

        eligible = [
            point
            for point in candidates
            if (
                point.is_eligible
                and point.observed_at > forecast_origin
                and point.assumed_available_at <= label_cutoff
            )
        ]

        if not eligible:
            return result(
                TargetAlignmentStatus.NO_ELIGIBLE_TARGET,
                reason=("No eligible observation within the permitted target window"),
            )

        ranked = sorted(
            eligible,
            key=lambda point: abs((point.observed_at - requested_at).total_seconds()),
        )

        if len(ranked) > 1:
            first_distance = abs((ranked[0].observed_at - requested_at).total_seconds())

            second_distance = abs((ranked[1].observed_at - requested_at).total_seconds())

            if first_distance == second_distance:
                return result(
                    TargetAlignmentStatus.AMBIGUOUS,
                    reason=("Multiple equally close target observations"),
                )

        return result(
            TargetAlignmentStatus.MATCHED,
            point=ranked[0],
        )
