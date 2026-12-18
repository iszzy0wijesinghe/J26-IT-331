"""Tests for combined Hollin Hill environmental ingestion."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from components.c3_forecasting.hollin_hill_config import (
    MOISTURE_COLUMNS,
    build_hollin_hill_registry,
)
from components.c3_forecasting.hollin_hill_environment import (
    ENVIRONMENT_VERSION,
    RAINFALL_SENSOR_ID,
    RAINFALL_ZONE_ID,
    TILT_SENSOR_ID,
    TILT_ZONE_ID,
    EnvironmentalSourceAssumptions,
    build_environment_registry,
    build_rainfall_mapping,
    build_tilt_mapping,
    ingest_hollin_hill_environment,
    validate_sha256,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)


@pytest.fixture
def assumptions():

    registry = SensorRegistry()

    return EnvironmentalSourceAssumptions(
        rainfall_kind="interval_amount",
        rainfall_unit=registry.get_family("rainfall_amount").canonical_unit,
        tilt_unit=registry.get_family("tilt").canonical_unit,
        rainfall_timezone="UTC",
        tilt_timezone="UTC",
        rainfall_timestamp_is_interval_end=True,
        acknowledge_provisional_metadata=True,
    )


def write_source(path, content):

    path.write_text(
        content,
        encoding="utf-8",
    )

    return path


def source_hash(path):

    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def source_arguments(tmp_path, assumptions):

    moisture_columns = ",".join(MOISTURE_COLUMNS.values())

    moisture_header = f"datetime,{moisture_columns}\n"

    moisture_path = write_source(
        tmp_path / "moisture.csv",
        moisture_header
        + "2021-01-16 00:00:00+00:00,"
        + "0.25,0.26,0.27,0.28,0.29\n"
        + "2021-01-16 00:30:00+00:00,"
        + "0.26,0.27,0.28,0.29,0.30\n"
        + "2021-01-16 01:00:00+00:00,"
        + "0.27,0.28,0.29,0.30,0.31\n",
    )

    rainfall_path = write_source(
        tmp_path / "rainfall.csv",
        "parameter-id,PRECIPITATION\n"
        "2021-01-16 00:00:00,0.0\n"
        "2021-01-16 00:30:00,0.1\n"
        "2021-01-16 01:00:00,0.2\n",
    )

    tilt_path = write_source(
        tmp_path / "tilt.csv",
        "TIMESTAMP,Baxis-25251\n"
        "2021-01-16 00:00:00,0.001\n"
        "2021-01-16 00:05:00,0.002\n"
        "2021-01-16 00:10:00,0.003\n",
    )

    return {
        "moisture_path": moisture_path,
        "rainfall_path": rainfall_path,
        "tilt_path": tilt_path,
        "assumptions": assumptions,
        "expected_moisture_sha256": source_hash(moisture_path),
        "expected_rainfall_sha256": source_hash(rainfall_path),
        "expected_tilt_sha256": source_hash(tilt_path),
        "imported_at": datetime(
            2021,
            1,
            17,
            tzinfo=UTC,
        ),
    }


@pytest.fixture
def environment(source_arguments):

    return ingest_hollin_hill_environment(**source_arguments)


def test_valid_assumptions(assumptions):

    assert assumptions.rainfall_kind == "interval_amount"

    assert assumptions.rainfall_family == "rainfall_amount"


def test_provisional_metadata_acknowledgement(assumptions):

    with pytest.raises(
        ValueError,
        match="Provisional source metadata",
    ):
        replace(
            assumptions,
            acknowledge_provisional_metadata=False,
        )


def test_unknown_rainfall_timestamp_reference(assumptions):

    with pytest.raises(
        ValueError,
        match="interval-end",
    ):
        replace(
            assumptions,
            rainfall_timestamp_is_interval_end=False,
        )


def test_unsupported_rainfall_kind(assumptions):

    with pytest.raises(
        ValueError,
        match="Unsupported rainfall",
    ):
        replace(
            assumptions,
            rainfall_kind="cumulative_counter",
        )


def test_empty_source_interpretation(assumptions):

    with pytest.raises(
        ValueError,
        match="cannot be empty",
    ):
        replace(
            assumptions,
            rainfall_unit="",
        )


def test_rainfall_intensity_family(assumptions):

    registry = SensorRegistry()

    intensity = replace(
        assumptions,
        rainfall_kind="intensity",
        rainfall_unit=registry.get_family("rainfall_intensity").canonical_unit,
    )

    assert intensity.rainfall_family == "rainfall_intensity"

    configuration = build_environment_registry(intensity)

    combined_registry = SensorRegistry(configuration)

    sensor = combined_registry.get_sensor(
        RAINFALL_ZONE_ID,
        RAINFALL_SENSOR_ID,
    )

    assert sensor.family == "rainfall_intensity"


def test_combined_registry(assumptions):

    configuration = build_environment_registry(assumptions)

    registry = SensorRegistry(configuration)

    assert registry.total_sensors == 7

    assert registry.version == ENVIRONMENT_VERSION


def test_original_registry_not_modified(assumptions):

    build_environment_registry(assumptions)

    original = build_hollin_hill_registry()

    assert len(original.sensors) == 5

    assert original.registry_version != ENVIRONMENT_VERSION


def test_rainfall_sensor_registration(assumptions):

    registry = SensorRegistry(build_environment_registry(assumptions))

    sensor = registry.get_sensor(
        RAINFALL_ZONE_ID,
        RAINFALL_SENSOR_ID,
    )

    assert sensor.family == "rainfall_amount"

    assert sensor.interval_seconds == 1800


def test_tilt_sensor_registration(assumptions):

    registry = SensorRegistry(build_environment_registry(assumptions))

    sensor = registry.get_sensor(
        TILT_ZONE_ID,
        TILT_SENSOR_ID,
    )

    assert sensor.family == "tilt"

    assert sensor.interval_seconds == 300


def test_rainfall_mapping(assumptions):

    mapping = build_rainfall_mapping(assumptions)

    assert mapping.timestamp_column == "parameter-id"

    assert mapping.sensors[0].value_column == "PRECIPITATION"

    assert mapping.sensors[0].sensor_instance_id == (RAINFALL_SENSOR_ID)


def test_tilt_mapping(assumptions):

    mapping = build_tilt_mapping(assumptions)

    assert mapping.timestamp_column == "TIMESTAMP"

    assert mapping.sensors[0].value_column == "Baxis-25251"

    assert mapping.sensors[0].sensor_instance_id == (TILT_SENSOR_ID)


def test_successful_combined_ingestion(environment):

    assert len(environment.ingestions) == 3

    assert len(environment.moisture.observations) == 15

    assert len(environment.rainfall.observations) == 3

    assert len(environment.tilt.observations) == 3


def test_environment_summary(environment):

    result = environment.summary()

    assert result["dataset_count"] == 3

    assert result["registered_sensors"] == 7

    assert result["total_observations"] == 21

    assert result["eligible_observations"] == 21

    assert result["unavailable_observations"] == 0


def test_rainfall_zero_preserved(environment):

    observation = environment.rainfall.observations[0]

    assert observation.normalized_value == 0.0

    assert observation.is_eligible_for_research


def test_sensor_locations_remain_separate(environment):

    assert environment.rainfall.observations[0].zone_id == (RAINFALL_ZONE_ID)

    assert environment.tilt.observations[0].zone_id == (TILT_ZONE_ID)

    moisture_zones = {observation.zone_id for observation in environment.moisture.observations}

    assert RAINFALL_ZONE_ID not in moisture_zones

    assert TILT_ZONE_ID not in moisture_zones


def test_missing_rainfall_preserved(source_arguments):

    path = source_arguments["rainfall_path"]

    with path.open("a", encoding="utf-8") as file:
        file.write("2021-01-16 01:30:00,\n")

    source_arguments["expected_rainfall_sha256"] = source_hash(path)

    result = ingest_hollin_hill_environment(**source_arguments)

    observation = result.rainfall.observations[-1]

    assert observation.normalized_value is None

    assert not observation.is_eligible_for_research


def test_rainfall_checksum_mismatch(source_arguments):

    source_arguments["expected_rainfall_sha256"] = "0" * 64

    with pytest.raises(
        ValueError,
        match="Source checksum mismatch",
    ):
        ingest_hollin_hill_environment(**source_arguments)


def test_tilt_checksum_mismatch(source_arguments):

    source_arguments["expected_tilt_sha256"] = "0" * 64

    with pytest.raises(
        ValueError,
        match="Source checksum mismatch",
    ):
        ingest_hollin_hill_environment(**source_arguments)


def test_moisture_checksum_mismatch(source_arguments):

    source_arguments["expected_moisture_sha256"] = "0" * 64

    with pytest.raises(
        ValueError,
        match="Source checksum mismatch",
    ):
        ingest_hollin_hill_environment(**source_arguments)


@pytest.mark.parametrize(
    "digest",
    [
        "",
        "0" * 63,
        "0" * 65,
        "z" * 64,
    ],
)
def test_invalid_sha256(digest):

    with pytest.raises(
        ValueError,
        match="Invalid expected SHA-256",
    ):
        validate_sha256(digest)


def test_empty_rainfall_source(source_arguments):

    path = source_arguments["rainfall_path"]

    path.write_text(
        "parameter-id,PRECIPITATION\n",
        encoding="utf-8",
    )

    source_arguments["expected_rainfall_sha256"] = source_hash(path)

    with pytest.raises(
        ValueError,
        match="No observations",
    ):
        ingest_hollin_hill_environment(**source_arguments)


def test_naive_import_timestamp_rejected(source_arguments):

    source_arguments["imported_at"] = datetime(
        2021,
        1,
        17,
    )

    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):
        ingest_hollin_hill_environment(**source_arguments)


def test_observation_identity_preserved(environment):

    observations = [
        observation
        for ingestion in environment.ingestions
        for observation in ingestion.observations
    ]

    identifiers = {observation.observation_id for observation in observations}

    assert len(identifiers) == len(observations)


def test_original_source_hashes_preserved(
    environment,
    source_arguments,
):

    result = environment.summary()

    hashes = result["research_metadata"]["source_file_sha256"]

    assert hashes["moisture"] == (source_arguments["expected_moisture_sha256"])

    assert hashes["rainfall"] == (source_arguments["expected_rainfall_sha256"])

    assert hashes["tilt"] == (source_arguments["expected_tilt_sha256"])


def test_metadata_remains_provisional(environment):

    result = environment.summary()

    assert result["source_assumptions"]["metadata_status"] == "PROVISIONAL"

    assert result["source_assumptions"]["rainfall_unit_verified"] is False

    assert result["source_assumptions"]["tilt_unit_verified"] is False


def test_no_rainfall_aggregation_approval(environment):

    assert environment.metadata["rainfall_aggregation_authorized"] is False


def test_no_unverified_spatial_merge(environment):

    result = environment.summary()

    assert result["spatial_integration_completed"] is False


def test_no_production_approval(environment):

    result = environment.summary()

    assert environment.production_approval is False

    assert result["production_approval"] is False

    assert result["landslide_event_labels_available"] is False
