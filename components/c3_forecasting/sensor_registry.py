"""Configurable environmental sensor registry for GeoNex C3."""

import json
import math
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    model_validator,
)

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent / "sensor_registry.json"


class UnknownSensorError(LookupError):
    """Raised when a sensor is not registered."""


class UnsupportedUnitError(ValueError):
    """Raised when a measurement unit is unsupported."""


class InvalidMeasurementError(ValueError):
    """Raised when a normalized measurement is invalid."""


class UnitConversion(BaseModel):
    """Affine measurement unit conversion."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    scale: FiniteFloat = Field(gt=0)

    offset: FiniteFloat = 0.0

    def convert(self, value: float) -> float:

        return value * self.scale + self.offset


class SensorFamily(BaseModel):
    """Configuration of one environmental measurement type."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    description: str = Field(min_length=1)

    canonical_unit: str = Field(min_length=1)

    minimum: FiniteFloat | None = None

    maximum: FiniteFloat | None = None

    measurement_kind: Literal[
        "instantaneous",
        "interval_total",
        "rate",
        "cumulative_counter",
    ]

    conversions: dict[str, UnitConversion]

    @model_validator(mode="after")
    def validate_family(self):

        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum cannot exceed maximum")

        if self.canonical_unit not in self.conversions:
            raise ValueError("Canonical unit conversion is missing")

        canonical_conversion = self.conversions[self.canonical_unit]

        if canonical_conversion.scale != 1.0 or canonical_conversion.offset != 0.0:
            raise ValueError("Canonical unit conversion must be an identity conversion")

        if any(not unit.strip() for unit in self.conversions):
            raise ValueError("Conversion unit names cannot be empty")

        return self


class SensorDefinition(BaseModel):
    """Authoritative mapping of one sensor instance."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    zone_id: str = Field(min_length=1)

    sensor_instance_id: str = Field(min_length=1)

    device_id: str = Field(min_length=1)

    family: str = Field(min_length=1)

    input_unit: str = Field(min_length=1)

    enabled: bool = True

    calibration_version: str = Field(min_length=1)

    calibration_scale: FiniteFloat = Field(
        default=1.0,
        gt=0,
    )

    calibration_offset: FiniteFloat = 0.0

    measurement_state: Literal[
        "calibrated",
        "raw",
    ] = "calibrated"

    interval_seconds: FiniteFloat | None = Field(
        default=None,
        gt=0,
    )

    backup_for_sensor_id: str | None = None

    @model_validator(mode="after")
    def validate_sensor(self):

        if self.measurement_state == "calibrated" and (
            self.calibration_scale != 1.0 or self.calibration_offset != 0.0
        ):
            raise ValueError("Already calibrated observations must not be calibrated again")

        if self.backup_for_sensor_id == self.sensor_instance_id:
            raise ValueError("A sensor cannot be its own backup")

        return self


class SensorRegistryConfig(BaseModel):
    """Validated C3 sensor registry configuration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    registry_version: str = Field(min_length=1)

    families: dict[str, SensorFamily]

    sensors: list[SensorDefinition]

    @model_validator(mode="after")
    def validate_registry(self):

        if not self.families:
            raise ValueError("At least one sensor family is required")

        seen = set()

        sensor_index = {}

        for sensor in self.sensors:
            key = (
                sensor.zone_id,
                sensor.sensor_instance_id,
            )

            if key in seen:
                raise ValueError(f"Duplicate sensor registration: {key}")

            seen.add(key)

            sensor_index[key] = sensor

            if sensor.family not in self.families:
                raise ValueError(f"Unknown sensor family: {sensor.family}")

            family = self.families[sensor.family]

            if sensor.input_unit not in family.conversions:
                raise ValueError(
                    f"Unsupported input unit {sensor.input_unit!r} for family {sensor.family!r}"
                )

        for sensor in self.sensors:
            if sensor.backup_for_sensor_id is None:
                continue

            primary_key = (
                sensor.zone_id,
                sensor.backup_for_sensor_id,
            )

            primary = sensor_index.get(primary_key)

            if primary is None:
                raise ValueError(f"Backup primary sensor is not registered: {primary_key}")

            if primary.family != sensor.family:
                raise ValueError("Primary and backup sensors must use the same measurement family")

            if primary.backup_for_sensor_id is not None:
                raise ValueError("Nested backup mappings are unsupported")

        return self


def load_sensor_registry(
    path: str | Path | None = None,
) -> SensorRegistryConfig:
    """Load the configurable sensor registry."""

    registry_path = Path(path) if path is not None else DEFAULT_REGISTRY_PATH

    if not registry_path.is_file():
        raise FileNotFoundError(f"Sensor registry not found: {registry_path}")

    with registry_path.open(
        "r",
        encoding="utf-8",
    ) as file:
        raw_config = json.load(file)

    return SensorRegistryConfig.model_validate(raw_config)


class SensorRegistry:
    """Resolve and normalize environmental measurements."""

    def __init__(
        self,
        config: SensorRegistryConfig | None = None,
    ) -> None:

        self.config = config if config is not None else load_sensor_registry()

        self._index = {
            (
                sensor.zone_id,
                sensor.sensor_instance_id,
            ): sensor
            for sensor in self.config.sensors
        }

    @property
    def version(self) -> str:

        return self.config.registry_version

    @property
    def total_sensors(self) -> int:

        return len(self._index)

    @property
    def supported_families(self) -> tuple[str, ...]:

        return tuple(sorted(self.config.families))

    def get_sensor(
        self,
        zone_id: str,
        sensor_instance_id: str,
    ) -> SensorDefinition:
        """Find a sensor using its zone and instance ID."""

        key = (
            zone_id,
            sensor_instance_id,
        )

        sensor = self._index.get(key)

        if sensor is None:
            raise UnknownSensorError(f"Sensor is not registered: {key}")

        return sensor

    def get_family(
        self,
        family_name: str,
    ) -> SensorFamily:

        if family_name not in self.config.families:
            raise ValueError(f"Unknown sensor family: {family_name}")

        return self.config.families[family_name]

    def list_sensors(
        self,
        *,
        zone_id: str | None = None,
        family: str | None = None,
        enabled_only: bool = True,
    ) -> tuple[SensorDefinition, ...]:

        sensors = []

        for sensor in self._index.values():
            if enabled_only and not sensor.enabled:
                continue

            if zone_id is not None and sensor.zone_id != zone_id:
                continue

            if family is not None and sensor.family != family:
                continue

            sensors.append(sensor)

        return tuple(
            sorted(
                sensors,
                key=lambda sensor: (
                    sensor.zone_id,
                    sensor.sensor_instance_id,
                ),
            )
        )

    def normalize(
        self,
        *,
        zone_id: str,
        sensor_instance_id: str,
        device_id: str,
        value: float | None,
        unit: str | None,
    ) -> float | None:
        """Validate and convert a measurement."""

        sensor = self.get_sensor(
            zone_id,
            sensor_instance_id,
        )

        if not sensor.enabled:
            raise InvalidMeasurementError("Sensor is disabled")

        if sensor.device_id != device_id:
            raise InvalidMeasurementError("Sensor device mapping does not match")

        if value is None:
            return None

        if isinstance(value, bool) or not isinstance(
            value,
            (int, float),
        ):
            raise InvalidMeasurementError("Measurement must be numeric")

        if not math.isfinite(value):
            raise InvalidMeasurementError("Measurement must be finite")

        if unit != sensor.input_unit:
            raise UnsupportedUnitError(f"Expected unit {sensor.input_unit!r}, received {unit!r}")

        family = self.get_family(sensor.family)

        conversion = family.conversions.get(unit)

        if conversion is None:
            raise UnsupportedUnitError(f"Unsupported unit: {unit!r}")

        calibrated_value = float(value)

        if sensor.measurement_state == "raw":
            calibrated_value = (
                calibrated_value * sensor.calibration_scale + sensor.calibration_offset
            )

        normalized = conversion.convert(calibrated_value)

        if not math.isfinite(normalized):
            raise InvalidMeasurementError("Normalized value must be finite")

        if family.minimum is not None and normalized < family.minimum:
            raise InvalidMeasurementError("Measurement is below the valid family minimum")

        if family.maximum is not None and normalized > family.maximum:
            raise InvalidMeasurementError("Measurement exceeds the valid family maximum")

        return normalized
