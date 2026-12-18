"""Evidence-based dynamic forecast timeline planning for GeoNex C3."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

PLANNER_VERSION = "1.0.0"


PositiveSeconds = Annotated[
    int,
    Field(gt=0),
]


class HorizonPlannerModel(BaseModel):
    """Base schema for forecast planning."""

    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
        str_strip_whitespace=True,
    )


class HorizonCapability(HorizonPlannerModel):
    """Research qualification for one forecast horizon."""

    horizon_seconds: PositiveSeconds

    status: Literal[
        "RESEARCH_QUALIFIED",
        "UNAVAILABLE",
    ]

    selected_method: (
        Literal[
            "PERSISTENCE",
            "ML",
        ]
        | None
    )

    selected_model_id: str | None

    production_approval: Literal[False]

    @model_validator(mode="after")
    def validate_selection(self) -> HorizonCapability:
        """Ensure qualification has a forecasting identity."""

        if self.status == "RESEARCH_QUALIFIED":
            if not self.selected_method:
                raise ValueError("Qualified horizon requires a method")

            if not self.selected_model_id:
                raise ValueError("Qualified horizon requires a model identity")

        else:
            if self.selected_method is not None or self.selected_model_id is not None:
                raise ValueError("Unavailable horizon cannot select a model")

        return self


class SensorCapability(HorizonPlannerModel):
    """Available research horizons for a particular sensor."""

    source_origin: Literal["EXTERNAL"]

    zone_id: str = Field(min_length=1)

    sensor_instance_id: str = Field(min_length=1)

    family: str = Field(min_length=1)

    canonical_unit: str = Field(min_length=1)

    dataset_version: str = Field(min_length=1)

    feature_version: str = Field(min_length=1)

    registry_version: str = Field(min_length=1)

    calibration_version: str = Field(min_length=1)

    cross_sensor_version: str | None = None

    evaluated_horizons_seconds: list[PositiveSeconds]

    qualified_research_horizons_seconds: list[PositiveSeconds]

    unavailable_horizons_seconds: list[PositiveSeconds]

    longest_qualified_horizon_seconds: PositiveSeconds | None

    horizon_results: list[HorizonCapability]

    operationally_supported_horizons: list[PositiveSeconds]

    production_approval: Literal[False]

    @model_validator(mode="after")
    def validate_horizons(self) -> SensorCapability:
        """Verify the capability summary against its details."""

        results = {item.horizon_seconds: item for item in self.horizon_results}

        if len(results) != len(self.horizon_results):
            raise ValueError("Duplicate horizon results")

        evaluated = set(self.evaluated_horizons_seconds)

        qualified = set(self.qualified_research_horizons_seconds)

        unavailable = set(self.unavailable_horizons_seconds)

        for values in (
            self.evaluated_horizons_seconds,
            self.qualified_research_horizons_seconds,
            self.unavailable_horizons_seconds,
        ):
            if len(values) != len(set(values)):
                raise ValueError("Duplicate capability horizons")

        if evaluated != set(results):
            raise ValueError("Evaluated horizon summary mismatch")

        actual_qualified = {
            horizon for horizon, item in results.items() if item.status == "RESEARCH_QUALIFIED"
        }

        actual_unavailable = {
            horizon for horizon, item in results.items() if item.status == "UNAVAILABLE"
        }

        if qualified != actual_qualified:
            raise ValueError("Qualified horizon summary mismatch")

        if unavailable != actual_unavailable:
            raise ValueError("Unavailable horizon summary mismatch")

        expected_longest = max(qualified) if qualified else None

        if self.longest_qualified_horizon_seconds != expected_longest:
            raise ValueError("Longest horizon summary mismatch")

        if self.operationally_supported_horizons:
            raise ValueError("Research report cannot contain operationally approved horizons")

        return self

    @property
    def qualified_horizons(self) -> set[int]:
        """Return exact qualified forecasting horizons."""

        return set(self.qualified_research_horizons_seconds)

    def lookup(
        self,
        horizon_seconds: int,
    ) -> HorizonCapability:
        """Find the capability for a specific horizon."""

        for item in self.horizon_results:
            if item.horizon_seconds == horizon_seconds:
                return item

        raise ValueError("Requested horizon was not evaluated")


class CapabilityReport(HorizonPlannerModel):
    """Validated retrospective forecasting capability report."""

    report_version: Literal["1.0.0"]

    assessment_context: Literal["RETROSPECTIVE"]

    split_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    total_sensor_groups: int = Field(ge=0)

    total_groups: int = Field(ge=0)

    qualified_groups: int = Field(ge=0)

    unavailable_groups: int = Field(ge=0)

    sensors: list[SensorCapability]

    production_approval: Literal[False]

    @model_validator(mode="after")
    def validate_report(self) -> CapabilityReport:
        """Verify capability report accounting."""

        if self.total_sensor_groups != len(self.sensors):
            raise ValueError("Sensor group count mismatch")

        total = sum(len(sensor.horizon_results) for sensor in self.sensors)

        qualified = sum(len(sensor.qualified_horizons) for sensor in self.sensors)

        if total != self.total_groups:
            raise ValueError("Forecast group count mismatch")

        if qualified != self.qualified_groups:
            raise ValueError("Qualified group count mismatch")

        if total - qualified != self.unavailable_groups:
            raise ValueError("Unavailable group count mismatch")

        return self


class PlannedSensorForecast(HorizonPlannerModel):
    """Selected forecasting method for a planned sensor point."""

    sensor_instance_id: str

    family: str

    unit: str

    method: Literal[
        "PERSISTENCE",
        "ML",
    ]

    model_id: str


class PlannedForecastPoint(HorizonPlannerModel):
    """One supported future timestamp."""

    target_at: datetime

    horizon_seconds: PositiveSeconds

    sensor_forecasts: list[PlannedSensorForecast]


class ForecastHorizonPlan(HorizonPlannerModel):
    """Research-only future forecast schedule."""

    planner_version: str = PLANNER_VERSION

    assessment_context: Literal["RETROSPECTIVE"] = "RETROSPECTIVE"

    split_sha256: str

    zone_id: str

    required_sensors: list[str]

    missing_sensors: list[str]

    forecast_origin: datetime

    requested_duration_seconds: PositiveSeconds | None

    requested_step_seconds: PositiveSeconds | None

    resolution_mode: Literal[
        "QUALIFIED_POINTS",
        "FIXED_STEP",
    ]

    status: Literal[
        "READY",
        "PARTIAL",
        "UNAVAILABLE",
    ]

    common_qualified_horizons_seconds: list[PositiveSeconds]

    longest_common_horizon_seconds: PositiveSeconds | None

    planned_duration_seconds: int = Field(ge=0)

    planned_until: datetime | None

    requested_endpoint_supported: bool | None

    points: list[PlannedForecastPoint]

    reasons: list[str]

    production_approval: Literal[False] = False


def load_capability_report(
    path: str | Path,
) -> CapabilityReport:
    """Load and validate a research capability report."""

    content = Path(path).read_text(encoding="utf-8")

    return CapabilityReport.model_validate_json(content)


def validate_positive_integer(
    value: int | None,
    *,
    name: str,
) -> None:
    """Validate optional positive integer durations."""

    if value is None:
        return

    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def find_required_sensors(
    report: CapabilityReport,
    *,
    zone_id: str,
    required_sensors: list[str],
) -> tuple[
    list[SensorCapability],
    list[str],
]:
    """Resolve exact research sensor identities for one zone."""

    matched = []

    missing = []

    for sensor_id in required_sensors:
        candidates = [
            sensor
            for sensor in report.sensors
            if (sensor.zone_id == zone_id and sensor.sensor_instance_id == sensor_id)
        ]

        if len(candidates) > 1:
            raise ValueError(f"Ambiguous capability records: {sensor_id}")

        if not candidates:
            missing.append(sensor_id)

        else:
            matched.append(candidates[0])

    return matched, missing


def common_horizons(
    sensors: list[SensorCapability],
) -> list[int]:
    """Find horizons qualified for every required sensor."""

    if not sensors:
        return []

    result = sensors[0].qualified_horizons

    for sensor in sensors[1:]:
        result.intersection_update(sensor.qualified_horizons)

    return sorted(result)


def choose_horizons(
    qualified: list[int],
    *,
    duration_seconds: int | None,
    step_seconds: int | None,
) -> list[int]:
    """Choose exact supported points without interpolation."""

    candidates = [
        horizon
        for horizon in qualified
        if (duration_seconds is None or horizon <= duration_seconds)
    ]

    if step_seconds is None:
        return candidates

    supported = set(candidates)

    planned = []

    expected = step_seconds

    # Stop at the first unsupported regular time point.
    # Do not create missing intermediate forecasts.
    while expected in supported:
        planned.append(expected)

        expected += step_seconds

    return planned


def build_forecast_horizon_plan(
    *,
    report: CapabilityReport,
    zone_id: str,
    required_sensors: list[str],
    forecast_origin: datetime,
    requested_duration_seconds: int | None = None,
    requested_step_seconds: int | None = None,
) -> ForecastHorizonPlan:
    """Plan a future research timeline from qualified horizons."""

    if forecast_origin.tzinfo is None or forecast_origin.utcoffset() is None:
        raise ValueError("Forecast origin must be timezone-aware")

    forecast_origin = forecast_origin.astimezone(UTC)

    if not zone_id.strip():
        raise ValueError("Zone identity is required")

    if not required_sensors:
        raise ValueError("At least one required sensor is necessary")

    normalized_sensors = [sensor.strip() for sensor in required_sensors]

    if any(not sensor for sensor in normalized_sensors):
        raise ValueError("Required sensor identities cannot be empty")

    if len(normalized_sensors) != len(set(normalized_sensors)):
        raise ValueError("Duplicate required sensor identity")

    normalized_sensors.sort()

    validate_positive_integer(
        requested_duration_seconds,
        name="Requested duration",
    )

    validate_positive_integer(
        requested_step_seconds,
        name="Requested step",
    )

    sensors, missing = find_required_sensors(
        report,
        zone_id=zone_id,
        required_sensors=normalized_sensors,
    )

    qualified = common_horizons(sensors) if not missing else []

    selected = choose_horizons(
        qualified,
        duration_seconds=requested_duration_seconds,
        step_seconds=requested_step_seconds,
    )

    reasons = []

    if missing:
        reasons.append("required_sensor_capability_missing")

    elif not qualified:
        reasons.append("no_common_qualified_horizons")

    elif not selected:
        reasons.append("requested_resolution_or_duration_unsupported")

    endpoint_supported = (
        requested_duration_seconds in selected if requested_duration_seconds is not None else None
    )

    if not selected:
        status = "UNAVAILABLE"

    elif endpoint_supported is False:
        status = "PARTIAL"

        reasons.append("requested_endpoint_not_qualified")

    elif (
        requested_step_seconds is not None
        and requested_duration_seconds is None
        and selected[-1] < max(qualified)
    ):
        status = "PARTIAL"

        reasons.append("fixed_step_grid_ends_at_first_unsupported_point")

    else:
        status = "READY"

    points = []

    for horizon in selected:
        planned_sensors = []

        for sensor in sensors:
            capability = sensor.lookup(horizon)

            if capability.selected_method is None or capability.selected_model_id is None:
                raise ValueError("Qualified model identity missing")

            planned_sensors.append(
                PlannedSensorForecast(
                    sensor_instance_id=(sensor.sensor_instance_id),
                    family=sensor.family,
                    unit=sensor.canonical_unit,
                    method=capability.selected_method,
                    model_id=capability.selected_model_id,
                )
            )

        points.append(
            PlannedForecastPoint(
                target_at=(forecast_origin + timedelta(seconds=horizon)),
                horizon_seconds=horizon,
                sensor_forecasts=planned_sensors,
            )
        )

    planned_duration = selected[-1] if selected else 0

    return ForecastHorizonPlan(
        split_sha256=report.split_sha256,
        zone_id=zone_id,
        required_sensors=normalized_sensors,
        missing_sensors=missing,
        forecast_origin=forecast_origin,
        requested_duration_seconds=(requested_duration_seconds),
        requested_step_seconds=(requested_step_seconds),
        resolution_mode=(
            "FIXED_STEP" if requested_step_seconds is not None else "QUALIFIED_POINTS"
        ),
        status=status,
        common_qualified_horizons_seconds=qualified,
        longest_common_horizon_seconds=(max(qualified) if qualified else None),
        planned_duration_seconds=planned_duration,
        planned_until=(points[-1].target_at if points else None),
        requested_endpoint_supported=endpoint_supported,
        points=points,
        reasons=reasons,
    )


def main() -> None:
    """Generate a research forecast schedule from a saved report."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 dynamic research horizon planner"))

    parser.add_argument(
        "--report",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--zone",
        required=True,
    )

    parser.add_argument(
        "--sensor",
        required=True,
        action="append",
    )

    parser.add_argument(
        "--origin",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--duration-seconds",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--step-seconds",
        type=int,
        default=None,
    )

    args = parser.parse_args()

    report = load_capability_report(args.report)

    plan = build_forecast_horizon_plan(
        report=report,
        zone_id=args.zone,
        required_sensors=args.sensor,
        forecast_origin=args.origin,
        requested_duration_seconds=(args.duration_seconds),
        requested_step_seconds=(args.step_seconds),
    )

    print(plan.model_dump_json(indent=4))


if __name__ == "__main__":
    main()
