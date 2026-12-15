"""Tests for the GeoNex C3 environmental sensor registry."""

import json

import pytest
from pydantic import ValidationError

from components.c3_forecasting.sensor_registry import (
    InvalidMeasurementError,
    SensorRegistry,
    SensorRegistryConfig,
    UnknownSensorError,
    UnsupportedUnitError,
    load_sensor_registry,
)


def make_sensor(
    *,
    sensor_id="SM-TEST-001",
    zone_id="TEST-Z01",
    device_id="TEST-DEVICE-001",
    family="soil_moisture",
    unit="%",
    **overrides,
):

    sensor = {
        "zone_id": zone_id,
        "sensor_instance_id": sensor_id,
        "device_id": device_id,
        "family": family,
        "input_unit": unit,
        "enabled": True,
        "calibration_version": "test-v1",
    }

    sensor.update(overrides)

    return sensor


def make_registry(*sensors):

    data = load_sensor_registry().model_dump()

    data["sensors"] = list(sensors)

    config = SensorRegistryConfig.model_validate(data)

    return SensorRegistry(config)


def normalize(
    registry,
    value,
    unit="%",
    *,
    sensor_id="SM-TEST-001",
    zone_id="TEST-Z01",
    device_id="TEST-DEVICE-001",
):

    return registry.normalize(
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        device_id=device_id,
        value=value,
        unit=unit,
    )


def test_default_registry():

    registry = SensorRegistry()

    assert registry.version == "1.0.0"
    assert registry.total_sensors == 0

    assert len(registry.supported_families) == 7


def test_sensor_registration():

    registry = make_registry(make_sensor())

    assert registry.total_sensors == 1

    sensor = registry.get_sensor(
        "TEST-Z01",
        "SM-TEST-001",
    )

    assert sensor.family == "soil_moisture"


def test_soil_moisture_conversion():

    registry = make_registry(make_sensor())

    assert normalize(
        registry,
        75.0,
    ) == pytest.approx(0.75)


def test_fraction_identity_conversion():

    registry = make_registry(make_sensor(unit="fraction"))

    assert normalize(
        registry,
        0.65,
        "fraction",
    ) == pytest.approx(0.65)


def test_rainfall_amount_conversion():

    registry = make_registry(
        make_sensor(
            family="rainfall_amount",
            unit="cm",
        )
    )

    assert normalize(
        registry,
        2.0,
        "cm",
    ) == pytest.approx(20.0)


def test_rainfall_intensity_conversion():

    registry = make_registry(
        make_sensor(
            family="rainfall_intensity",
            unit="mm/min",
        )
    )

    assert normalize(
        registry,
        0.5,
        "mm/min",
    ) == pytest.approx(30.0)


def test_temperature_conversion():

    registry = make_registry(
        make_sensor(
            family="temperature",
            unit="degF",
        )
    )

    assert normalize(
        registry,
        86.0,
        "degF",
    ) == pytest.approx(30.0)


def test_humidity_conversion():

    registry = make_registry(
        make_sensor(
            family="humidity",
            unit="fraction",
        )
    )

    assert normalize(
        registry,
        0.85,
        "fraction",
    ) == pytest.approx(85.0)


def test_tilt_conversion():

    registry = make_registry(
        make_sensor(
            family="tilt",
            unit="rad",
        )
    )

    assert normalize(
        registry,
        0.1,
        "rad",
    ) == pytest.approx(5.7295779513)


def test_vibration_conversion():

    registry = make_registry(
        make_sensor(
            family="vibration",
            unit="g",
        )
    )

    assert normalize(
        registry,
        1.0,
        "g",
    ) == pytest.approx(9.80665)


def test_missing_value_preserved():

    registry = make_registry(make_sensor())

    assert (
        normalize(
            registry,
            None,
        )
        is None
    )


def test_zero_value_preserved():

    registry = make_registry(make_sensor())

    assert (
        normalize(
            registry,
            0.0,
        )
        == 0.0
    )


def test_unknown_sensor_rejected():

    registry = make_registry()

    with pytest.raises(UnknownSensorError):
        normalize(registry, 75.0)


def test_disabled_sensor_rejected():

    registry = make_registry(make_sensor(enabled=False))

    with pytest.raises(InvalidMeasurementError):
        normalize(registry, 75.0)


def test_wrong_device_rejected():

    registry = make_registry(make_sensor())

    with pytest.raises(InvalidMeasurementError):
        normalize(
            registry,
            75.0,
            device_id="WRONG-DEVICE",
        )


def test_wrong_unit_rejected():

    registry = make_registry(make_sensor())

    with pytest.raises(UnsupportedUnitError):
        normalize(
            registry,
            0.75,
            "fraction",
        )


def test_missing_unit_rejected():

    registry = make_registry(make_sensor())

    with pytest.raises(UnsupportedUnitError):
        normalize(
            registry,
            75.0,
            None,
        )


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        "75",
    ],
)
def test_invalid_numeric_values(value):

    registry = make_registry(make_sensor())

    with pytest.raises(InvalidMeasurementError):
        normalize(registry, value)


def test_above_valid_range():

    registry = make_registry(make_sensor())

    with pytest.raises(InvalidMeasurementError):
        normalize(registry, 120.0)


def test_below_valid_range():

    registry = make_registry(make_sensor())

    with pytest.raises(InvalidMeasurementError):
        normalize(registry, -10.0)


def test_raw_sensor_calibration():

    registry = make_registry(
        make_sensor(
            measurement_state="raw",
            calibration_scale=1.1,
            calibration_offset=5.0,
        )
    )

    assert normalize(
        registry,
        50.0,
    ) == pytest.approx(0.60)


def test_double_calibration_prevented():

    with pytest.raises(ValidationError):
        make_registry(
            make_sensor(
                measurement_state="calibrated",
                calibration_scale=1.2,
            )
        )


def test_multiple_zones():

    registry = make_registry(
        make_sensor(zone_id="TEST-Z01"),
        make_sensor(zone_id="TEST-Z02"),
    )

    assert registry.total_sensors == 2

    assert len(registry.list_sensors(zone_id="TEST-Z01")) == 1


def test_multiple_sensor_families():

    registry = make_registry(
        make_sensor(),
        make_sensor(
            sensor_id="RAIN-TEST-001",
            family="rainfall_amount",
            unit="mm",
        ),
    )

    assert len(registry.list_sensors(family="rainfall_amount")) == 1


def test_duplicate_sensor_rejected():

    with pytest.raises(ValidationError):
        make_registry(
            make_sensor(),
            make_sensor(),
        )


def test_unknown_family_rejected():

    with pytest.raises(ValidationError):
        make_registry(make_sensor(family="unknown_family"))


def test_invalid_unit_configuration():

    with pytest.raises(ValidationError):
        make_registry(make_sensor(unit="unknown_unit"))


def test_backup_mapping():

    registry = make_registry(
        make_sensor(),
        make_sensor(
            sensor_id="SM-BACKUP-001",
            backup_for_sensor_id="SM-TEST-001",
        ),
    )

    backup = registry.get_sensor(
        "TEST-Z01",
        "SM-BACKUP-001",
    )

    assert backup.backup_for_sensor_id == "SM-TEST-001"


def test_unknown_backup_primary_rejected():

    with pytest.raises(ValidationError):
        make_registry(make_sensor(backup_for_sensor_id="UNKNOWN"))


def test_backup_family_mismatch_rejected():

    with pytest.raises(ValidationError):
        make_registry(
            make_sensor(),
            make_sensor(
                sensor_id="RAIN-BACKUP-001",
                family="rainfall_amount",
                unit="mm",
                backup_for_sensor_id="SM-TEST-001",
            ),
        )


def test_custom_sensor_family():

    data = load_sensor_registry().model_dump()

    data["families"]["water_pressure"] = {
        "description": "Water pressure",
        "canonical_unit": "kPa",
        "minimum": None,
        "maximum": None,
        "measurement_kind": "instantaneous",
        "conversions": {
            "kPa": {
                "scale": 1.0,
                "offset": 0.0,
            }
        },
    }

    data["sensors"] = [
        make_sensor(
            family="water_pressure",
            unit="kPa",
        )
    ]

    registry = SensorRegistry(SensorRegistryConfig.model_validate(data))

    assert normalize(
        registry,
        12.5,
        "kPa",
    ) == pytest.approx(12.5)


def test_invalid_family_bounds():

    data = load_sensor_registry().model_dump()

    data["families"]["soil_moisture"]["minimum"] = 2.0

    with pytest.raises(ValidationError):
        SensorRegistryConfig.model_validate(data)


def test_custom_registry_file(tmp_path):

    data = load_sensor_registry().model_dump()

    data["sensors"] = [make_sensor()]

    path = tmp_path / "custom_registry.json"

    path.write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    registry = SensorRegistry(load_sensor_registry(path))

    assert registry.total_sensors == 1


def test_missing_registry_file(tmp_path):

    with pytest.raises(FileNotFoundError):
        load_sensor_registry(tmp_path / "missing.json")


def test_disabled_sensor_listing():

    registry = make_registry(make_sensor(enabled=False))

    assert registry.list_sensors() == ()

    assert len(registry.list_sensors(enabled_only=False)) == 1
