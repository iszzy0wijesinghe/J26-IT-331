"""Hollin Hill research configuration for GeoNex C3."""

import argparse
import json
from pathlib import Path

from components.c3_forecasting.external_dataset_config import (
    ExternalDatasetConfig,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistryConfig,
    load_sensor_registry,
)

CONFIG_VERSION = "hollin-hill-moisture-1.0.0"

SOURCE_REFERENCE = "https://doi.org/10.5281/zenodo.13118624"

MOISTURE_COLUMNS = {
    "01": "1_5TE_20cm_Moisture",
    "03": "3_5TE_20cm_Moisture",
    "04": "4_5TE_20cm_Moisture",
    "05": "5_5TE_20cm_Moisture",
    "06": "6_5TE_20cm_Moisture",
}

MOISTURE_FILENAME = "Moisture_20cm_all_locations.csv"


def build_hollin_hill_registry() -> SensorRegistryConfig:
    """Create a separate external research sensor registry."""

    data = load_sensor_registry().model_dump()

    data["registry_version"] = CONFIG_VERSION

    data["sensors"] = []

    for location in MOISTURE_COLUMNS:
        data["sensors"].append(
            {
                "zone_id": f"HH-LOCATION-{location}",
                "sensor_instance_id": (f"HH-SM-{location}"),
                "device_id": (f"HH-RESEARCH-DEVICE-{location}"),
                "family": "soil_moisture",
                "input_unit": "fraction",
                "enabled": True,
                "calibration_version": ("hh-source-values-provisional-v1"),
                "calibration_scale": 1.0,
                "calibration_offset": 0.0,
                "measurement_state": "calibrated",
                "interval_seconds": 1800,
                "backup_for_sensor_id": None,
            }
        )

    return SensorRegistryConfig.model_validate(data)


def build_moisture_mapping() -> ExternalDatasetConfig:
    """Create the mapping for the original moisture CSV."""

    sensors = []

    for location, column in MOISTURE_COLUMNS.items():
        sensors.append(
            {
                "value_column": column,
                "zone_id": (f"HH-LOCATION-{location}"),
                "sensor_instance_id": (f"HH-SM-{location}"),
                "device_id": (f"HH-RESEARCH-DEVICE-{location}"),
                "input_unit": "fraction",
                "missing_tokens": [
                    "",
                    "NA",
                    "NaN",
                    "NULL",
                ],
            }
        )

    return ExternalDatasetConfig.model_validate(
        {
            "mapping_version": CONFIG_VERSION,
            "dataset_id": "HH-MOISTURE-20CM",
            "dataset_name": ("Hollin Hill historical 20cm moisture"),
            "source_reference": SOURCE_REFERENCE,
            "source_origin": "EXTERNAL",
            "data_purpose": "RESEARCH",
            "timestamp_column": "datetime",
            "timestamp_format": ("%Y-%m-%d %H:%M:%S%z"),
            "source_timezone": "UTC",
            "delimiter": ",",
            "encoding": "utf-8-sig",
            "maximum_rows": 1000000,
            "maximum_file_bytes": 100000000,
            "sensors": sensors,
        }
    )


def build_research_metadata() -> dict:
    """Document source assumptions and research limitations."""

    return {
        "configuration_version": CONFIG_VERSION,
        "dataset_id": "HH-MOISTURE-20CM",
        "source_reference": SOURCE_REFERENCE,
        "source_filename": MOISTURE_FILENAME,
        "dataset_kind": "REAL_EXTERNAL_OBSERVATIONS",
        "data_purpose": "RESEARCH",
        "source_origin": "EXTERNAL",
        "assessment_context": "RETROSPECTIVE",
        "timestamp_column": "datetime",
        "timestamp_offset": "UTC",
        "nominal_interval_seconds": 1800,
        "measurement_family": "soil_moisture",
        "measurement_unit": "fraction",
        "measurement_unit_verified": False,
        "measurement_unit_assumption": (
            "Source moisture values are provisionally "
            "interpreted as fractional moisture values "
            "without additional scaling."
        ),
        "source_calibration_verified": False,
        "additional_calibration_applied": False,
        "sensor_identity_policy": ("Research-specific logical identifiers"),
        "spatial_grouping_policy": (
            "Each monitoring location remains separate until spatial relationships are verified."
        ),
        "rainfall_included": False,
        "tilt_included": False,
        "historical_availability_verified": False,
        "operational_zone_mapping_verified": False,
        "landslide_event_labels_available": False,
        "production_approval": False,
    }


def write_json(
    path: Path,
    content: dict,
) -> None:

    path.write_text(
        json.dumps(
            content,
            indent=4,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def generate_hollin_hill_configuration(
    output_directory: str | Path,
) -> dict:

    directory = Path(output_directory)

    directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    registry = build_hollin_hill_registry()

    mapping = build_moisture_mapping()

    registry_path = directory / "sensor_registry.json"

    mapping_path = directory / "moisture_mapping.json"

    metadata_path = directory / "research_metadata.json"

    write_json(
        registry_path,
        registry.model_dump(mode="json"),
    )

    write_json(
        mapping_path,
        mapping.model_dump(mode="json"),
    )

    write_json(
        metadata_path,
        build_research_metadata(),
    )

    return {
        "registry_path": str(registry_path),
        "mapping_path": str(mapping_path),
        "metadata_path": str(metadata_path),
        "registered_sensors": len(registry.sensors),
        "production_approval": False,
    }


def main() -> None:

    parser = argparse.ArgumentParser(description=("Generate Hollin Hill C3 research configuration"))

    parser.add_argument(
        "--output",
        default=("experiments/c3/research_runs/hollin_hill_config"),
    )

    args = parser.parse_args()

    result = generate_hollin_hill_configuration(args.output)

    print(
        json.dumps(
            result,
            indent=4,
        )
    )


if __name__ == "__main__":
    main()
