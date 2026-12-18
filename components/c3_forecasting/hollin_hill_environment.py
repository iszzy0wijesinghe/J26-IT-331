"""Combined Hollin Hill environmental research ingestion for GeoNex C3."""

import argparse
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from components.c3_forecasting.external_dataset_adapter import (
    ExternalDatasetAdapter,
)
from components.c3_forecasting.external_dataset_config import (
    ExternalDatasetConfig,
)
from components.c3_forecasting.external_evidence import (
    ExternalIngestionResult,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.hollin_hill_config import (
    SOURCE_REFERENCE,
    build_hollin_hill_registry,
    build_moisture_mapping,
    build_research_metadata,
)
from components.c3_forecasting.hollin_hill_ingestion import (
    EXPECTED_MOISTURE_SHA256,
    build_hollin_hill_replay_config,
)
from components.c3_forecasting.replay_config import ReplayConfig
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
)

ENVIRONMENT_VERSION = "hollin-hill-environment-1.0.0"

RAINFALL_DATASET_ID = "HH-RAINFALL"

TILT_DATASET_ID = "HH-DOWNSLOPE-TILT"

RAINFALL_ZONE_ID = "HH-WEATHER-SITE"

RAINFALL_SENSOR_ID = "HH-RAIN-01"

RAINFALL_DEVICE_ID = "HH-RESEARCH-WEATHER-01"

TILT_ZONE_ID = "HH-HEADSCARP"

TILT_SENSOR_ID = "HH-TILT-25251"

TILT_DEVICE_ID = "HH-RESEARCH-TILT-25251"

RAINFALL_TIMESTAMP_COLUMN = "parameter-id"

RAINFALL_VALUE_COLUMN = "PRECIPITATION"

TILT_TIMESTAMP_COLUMN = "TIMESTAMP"

TILT_VALUE_COLUMN = "Baxis-25251"

ENVIRONMENT_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

MISSING_TOKENS = ("", "NA", "NaN", "NULL")

RainfallKind = Literal["interval_amount", "intensity"]


@dataclass(frozen=True, slots=True)
class EnvironmentalSourceAssumptions:
    """Explicitly record provisional source interpretations."""

    rainfall_kind: RainfallKind

    rainfall_unit: str

    tilt_unit: str

    rainfall_timezone: str

    tilt_timezone: str

    rainfall_timestamp_is_interval_end: bool

    acknowledge_provisional_metadata: bool

    def __post_init__(self) -> None:

        if self.rainfall_kind not in {
            "interval_amount",
            "intensity",
        }:
            raise ValueError("Unsupported rainfall measurement kind")

        for value in (
            self.rainfall_unit,
            self.tilt_unit,
            self.rainfall_timezone,
            self.tilt_timezone,
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Source interpretation cannot be empty")

        if self.rainfall_timestamp_is_interval_end is not True:
            raise ValueError("Rainfall requires an explicit interval-end assumption")

        if self.acknowledge_provisional_metadata is not True:
            raise ValueError("Provisional source metadata must be acknowledged")

    @property
    def rainfall_family(self) -> str:

        if self.rainfall_kind == "interval_amount":
            return "rainfall_amount"

        return "rainfall_intensity"

    def summary(self) -> dict:

        return {
            "rainfall_kind": self.rainfall_kind,
            "rainfall_family": self.rainfall_family,
            "rainfall_unit": self.rainfall_unit,
            "tilt_unit": self.tilt_unit,
            "rainfall_timezone": self.rainfall_timezone,
            "tilt_timezone": self.tilt_timezone,
            "rainfall_timestamp_is_interval_end": (self.rainfall_timestamp_is_interval_end),
            "rainfall_kind_verified": False,
            "rainfall_unit_verified": False,
            "tilt_unit_verified": False,
            "rainfall_timezone_verified": False,
            "tilt_timezone_verified": False,
            "rainfall_timestamp_reference_verified": False,
            "tilt_reference_verified": False,
            "spatial_mapping_verified": False,
            "metadata_status": "PROVISIONAL",
            "production_approval": False,
        }


def validate_sha256(value: str) -> str:

    if not isinstance(value, str):
        raise ValueError("Expected SHA-256 must be a string")

    if re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        raise ValueError("Invalid expected SHA-256")

    return value.lower()


def build_environment_registry(
    assumptions: EnvironmentalSourceAssumptions,
) -> SensorRegistryConfig:
    """Extend the moisture research registry without modifying it."""

    data = build_hollin_hill_registry().model_dump()

    data["registry_version"] = ENVIRONMENT_VERSION

    data["sensors"].extend(
        [
            {
                "zone_id": RAINFALL_ZONE_ID,
                "sensor_instance_id": RAINFALL_SENSOR_ID,
                "device_id": RAINFALL_DEVICE_ID,
                "family": assumptions.rainfall_family,
                "input_unit": assumptions.rainfall_unit,
                "enabled": True,
                "calibration_version": ("hh-rainfall-provisional-v1"),
                "calibration_scale": 1.0,
                "calibration_offset": 0.0,
                "measurement_state": "calibrated",
                "interval_seconds": 1800,
                "backup_for_sensor_id": None,
            },
            {
                "zone_id": TILT_ZONE_ID,
                "sensor_instance_id": TILT_SENSOR_ID,
                "device_id": TILT_DEVICE_ID,
                "family": "tilt",
                "input_unit": assumptions.tilt_unit,
                "enabled": True,
                "calibration_version": ("hh-tilt-provisional-v1"),
                "calibration_scale": 1.0,
                "calibration_offset": 0.0,
                "measurement_state": "calibrated",
                "interval_seconds": 300,
                "backup_for_sensor_id": None,
            },
        ]
    )

    return SensorRegistryConfig.model_validate(data)


def build_rainfall_mapping(
    assumptions: EnvironmentalSourceAssumptions,
) -> ExternalDatasetConfig:
    """Create the mapping for the original rainfall CSV."""

    return ExternalDatasetConfig.model_validate(
        {
            "mapping_version": ENVIRONMENT_VERSION,
            "dataset_id": RAINFALL_DATASET_ID,
            "dataset_name": "Hollin Hill historical precipitation",
            "source_reference": SOURCE_REFERENCE,
            "source_origin": "EXTERNAL",
            "data_purpose": "RESEARCH",
            "timestamp_column": RAINFALL_TIMESTAMP_COLUMN,
            "timestamp_format": ENVIRONMENT_TIMESTAMP_FORMAT,
            "source_timezone": assumptions.rainfall_timezone,
            "delimiter": ",",
            "encoding": "utf-8-sig",
            "maximum_rows": 1000000,
            "maximum_file_bytes": 100000000,
            "sensors": [
                {
                    "value_column": RAINFALL_VALUE_COLUMN,
                    "zone_id": RAINFALL_ZONE_ID,
                    "sensor_instance_id": RAINFALL_SENSOR_ID,
                    "device_id": RAINFALL_DEVICE_ID,
                    "input_unit": assumptions.rainfall_unit,
                    "missing_tokens": list(MISSING_TOKENS),
                }
            ],
        }
    )


def build_tilt_mapping(
    assumptions: EnvironmentalSourceAssumptions,
) -> ExternalDatasetConfig:
    """Create the mapping for the original downslope tilt CSV."""

    return ExternalDatasetConfig.model_validate(
        {
            "mapping_version": ENVIRONMENT_VERSION,
            "dataset_id": TILT_DATASET_ID,
            "dataset_name": "Hollin Hill downslope tilt",
            "source_reference": SOURCE_REFERENCE,
            "source_origin": "EXTERNAL",
            "data_purpose": "RESEARCH",
            "timestamp_column": TILT_TIMESTAMP_COLUMN,
            "timestamp_format": ENVIRONMENT_TIMESTAMP_FORMAT,
            "source_timezone": assumptions.tilt_timezone,
            "delimiter": ",",
            "encoding": "utf-8-sig",
            "maximum_rows": 1000000,
            "maximum_file_bytes": 100000000,
            "sensors": [
                {
                    "value_column": TILT_VALUE_COLUMN,
                    "zone_id": TILT_ZONE_ID,
                    "sensor_instance_id": TILT_SENSOR_ID,
                    "device_id": TILT_DEVICE_ID,
                    "input_unit": assumptions.tilt_unit,
                    "missing_tokens": list(MISSING_TOKENS),
                }
            ],
        }
    )


def ingest_checked_source(
    *,
    path: str | Path,
    registry: SensorRegistry,
    mapping: ExternalDatasetConfig,
    expected_sha256: str,
    imported_at: datetime,
) -> ExternalIngestionResult:

    expected = validate_sha256(expected_sha256)

    adapter = ExternalDatasetAdapter(
        registry=registry,
        config=mapping,
    )

    ingestion = adapter.ingest(
        path,
        imported_at=imported_at,
    )

    if ingestion.source_file_sha256 != expected:
        raise ValueError(f"Source checksum mismatch: {mapping.dataset_id}")

    if not ingestion.observations:
        raise ValueError(f"No observations available: {mapping.dataset_id}")

    return ingestion


def summarize_source(
    ingestion: ExternalIngestionResult,
) -> dict:

    sensor_counts: dict = {}

    eligible_total = 0

    for observation in ingestion.observations:
        sensor_id = observation.sensor_instance_id

        if sensor_id not in sensor_counts:
            sensor_counts[sensor_id] = {
                "zone_id": observation.zone_id,
                "family": observation.family,
                "unit": observation.canonical_unit,
                "total": 0,
                "eligible": 0,
                "unavailable": 0,
                "first_observed_at": None,
                "last_observed_at": None,
                "first_eligible_at": None,
                "last_eligible_at": None,
            }

        counts = sensor_counts[sensor_id]

        timestamp = observation.observed_at.isoformat()

        counts["total"] += 1

        if counts["first_observed_at"] is None:
            counts["first_observed_at"] = timestamp

        counts["last_observed_at"] = timestamp

        if observation.is_eligible_for_research:
            counts["eligible"] += 1

            eligible_total += 1

            if counts["first_eligible_at"] is None:
                counts["first_eligible_at"] = timestamp

            counts["last_eligible_at"] = timestamp

        else:
            counts["unavailable"] += 1

    for counts in sensor_counts.values():
        counts["eligible_fraction"] = counts["eligible"] / counts["total"]

    return {
        "ingestion": ingestion.summary(),
        "total_observations": len(ingestion.observations),
        "eligible_observations": eligible_total,
        "unavailable_observations": (len(ingestion.observations) - eligible_total),
        "sensor_counts": sensor_counts,
    }


@dataclass(frozen=True, slots=True)
class HollinHillEnvironmentalData:
    registry: SensorRegistry

    moisture: ExternalIngestionResult

    rainfall: ExternalIngestionResult

    tilt: ExternalIngestionResult

    replay: HistoricalReplayEngine

    assumptions: EnvironmentalSourceAssumptions

    metadata: dict

    @property
    def ingestions(self) -> tuple[ExternalIngestionResult, ...]:

        return (
            self.moisture,
            self.rainfall,
            self.tilt,
        )

    @property
    def production_approval(self) -> bool:

        return False

    def summary(self) -> dict:

        sources = {
            "moisture": summarize_source(self.moisture),
            "rainfall": summarize_source(self.rainfall),
            "tilt": summarize_source(self.tilt),
        }

        return {
            "environment_version": ENVIRONMENT_VERSION,
            "assessment_context": "RETROSPECTIVE",
            "source_origin": "EXTERNAL",
            "data_purpose": "RESEARCH",
            "registry_version": self.registry.version,
            "registered_sensors": self.registry.total_sensors,
            "dataset_count": len(self.ingestions),
            "source_assumptions": self.assumptions.summary(),
            "research_metadata": self.metadata,
            "sources": sources,
            "total_observations": sum(source["total_observations"] for source in sources.values()),
            "eligible_observations": sum(
                source["eligible_observations"] for source in sources.values()
            ),
            "unavailable_observations": sum(
                source["unavailable_observations"] for source in sources.values()
            ),
            "replay_configuration": (self.replay.config.model_dump(mode="json")),
            "replay_policy_sha256": self.replay.policy_sha256,
            "landslide_event_labels_available": False,
            "spatial_integration_completed": False,
            "production_approval": False,
        }


def ingest_hollin_hill_environment(
    *,
    moisture_path: str | Path,
    rainfall_path: str | Path,
    tilt_path: str | Path,
    assumptions: EnvironmentalSourceAssumptions,
    expected_rainfall_sha256: str,
    expected_tilt_sha256: str,
    expected_moisture_sha256: str = EXPECTED_MOISTURE_SHA256,
    imported_at: datetime | None = None,
    replay_config: ReplayConfig | None = None,
) -> HollinHillEnvironmentalData:
    """Load three independently identified historical datasets."""

    if imported_at is None:
        imported_at = datetime.now(UTC)

    if imported_at.tzinfo is None or imported_at.utcoffset() is None:
        raise ValueError("Import timestamp must be timezone-aware")

    imported_at = imported_at.astimezone(UTC)

    registry = SensorRegistry(build_environment_registry(assumptions))

    moisture = ingest_checked_source(
        path=moisture_path,
        registry=registry,
        mapping=build_moisture_mapping(),
        expected_sha256=expected_moisture_sha256,
        imported_at=imported_at,
    )

    rainfall = ingest_checked_source(
        path=rainfall_path,
        registry=registry,
        mapping=build_rainfall_mapping(assumptions),
        expected_sha256=expected_rainfall_sha256,
        imported_at=imported_at,
    )

    tilt = ingest_checked_source(
        path=tilt_path,
        registry=registry,
        mapping=build_tilt_mapping(assumptions),
        expected_sha256=expected_tilt_sha256,
        imported_at=imported_at,
    )

    if replay_config is None:
        config_data = build_hollin_hill_replay_config().model_dump()

        config_data["replay_version"] = ENVIRONMENT_VERSION

        replay_config = ReplayConfig.model_validate(config_data)

    replay = HistoricalReplayEngine(
        [
            moisture,
            rainfall,
            tilt,
        ],
        config=replay_config,
    )

    metadata = {
        "environment_version": ENVIRONMENT_VERSION,
        "source_reference": SOURCE_REFERENCE,
        "moisture_metadata": build_research_metadata(),
        "environmental_source_assumptions": (assumptions.summary()),
        "moisture_included": True,
        "rainfall_included": True,
        "tilt_included": True,
        "source_file_sha256": {
            "moisture": moisture.source_file_sha256,
            "rainfall": rainfall.source_file_sha256,
            "tilt": tilt.source_file_sha256,
        },
        "availability_assumption": (replay_config.availability_policy),
        "assumed_availability_delay_seconds": (replay_config.assumed_availability_delay_seconds),
        "spatial_grouping_policy": (
            "Preserve original research sensor locations without unverified cross-zone assignments."
        ),
        "rainfall_aggregation_authorized": False,
        "historical_availability_verified": False,
        "operational_zone_mapping_verified": False,
        "landslide_event_labels_available": False,
        "production_approval": False,
    }

    return HollinHillEnvironmentalData(
        registry=registry,
        moisture=moisture,
        rainfall=rainfall,
        tilt=tilt,
        replay=replay,
        assumptions=assumptions,
        metadata=metadata,
    )


def main() -> None:

    parser = argparse.ArgumentParser(
        description=(
            "Load Hollin Hill moisture, rainfall and tilt for provisional retrospective research."
        )
    )

    parser.add_argument("--moisture", required=True)

    parser.add_argument("--rainfall", required=True)

    parser.add_argument("--tilt", required=True)

    parser.add_argument(
        "--moisture-sha256",
        default=EXPECTED_MOISTURE_SHA256,
    )

    parser.add_argument(
        "--rainfall-sha256",
        required=True,
    )

    parser.add_argument(
        "--tilt-sha256",
        required=True,
    )

    parser.add_argument(
        "--rainfall-kind",
        required=True,
        choices=[
            "interval_amount",
            "intensity",
        ],
    )

    parser.add_argument(
        "--rainfall-unit",
        required=True,
    )

    parser.add_argument(
        "--tilt-unit",
        required=True,
    )

    parser.add_argument(
        "--rainfall-timezone",
        required=True,
    )

    parser.add_argument(
        "--tilt-timezone",
        required=True,
    )

    parser.add_argument(
        "--assume-rainfall-interval-end",
        action="store_true",
    )

    parser.add_argument(
        "--acknowledge-provisional-metadata",
        action="store_true",
    )

    parser.add_argument(
        "--output",
        default=("experiments/c3/research_runs/hh_environment_ingestion.json"),
    )

    args = parser.parse_args()

    assumptions = EnvironmentalSourceAssumptions(
        rainfall_kind=args.rainfall_kind,
        rainfall_unit=args.rainfall_unit,
        tilt_unit=args.tilt_unit,
        rainfall_timezone=args.rainfall_timezone,
        tilt_timezone=args.tilt_timezone,
        rainfall_timestamp_is_interval_end=(args.assume_rainfall_interval_end),
        acknowledge_provisional_metadata=(args.acknowledge_provisional_metadata),
    )

    result = ingest_hollin_hill_environment(
        moisture_path=args.moisture,
        rainfall_path=args.rainfall,
        tilt_path=args.tilt,
        assumptions=assumptions,
        expected_moisture_sha256=args.moisture_sha256,
        expected_rainfall_sha256=args.rainfall_sha256,
        expected_tilt_sha256=args.tilt_sha256,
    )

    summary = result.summary()

    output_path = Path(args.output)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    output = json.dumps(
        summary,
        indent=4,
        allow_nan=False,
    )

    output_path.write_text(
        output + "\n",
        encoding="utf-8",
    )

    print(output)

    print("Environmental ingestion report:", output_path)


if __name__ == "__main__":
    main()
